from collections.abc import Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from dataclasses import field
import errno
import hashlib
import json
import os
from pathlib import PurePosixPath
from pathlib import Path
import stat
import subprocess
import tempfile
import threading
from typing import Callable, Iterator

from agent_review.git_context import (
    RepositoryContext,
    ReviewScope,
    _git_command,
    _git_environment,
    isolated_git_session,
    run_git,
)
from agent_review.models import CoverageReport, DroppedPath


SECRET_NAMES = {
    ".env",
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    "credentials",
    "credentials.json",
    "secrets",
    "secrets.json",
}
SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx")
SECRET_DIRS = {".ssh", ".aws", ".gnupg"}
EXECUTION_CONFIG_DIRS = {".claude", ".codex", ".agents", ".grok", ".cursor"}
# `.cursorrules`/`.cursorignore`: precautionary, not measured exploitable -
# planted alongside AGENTS.md/.claude/CLAUDE.md, Grok Build 1.0.5's `grok
# inspect --json` reported projectInstructions: 2 (only the latter two).
# Kept anyway: Grok enables Cursor-format compatibility and this costs nothing.
EXECUTION_CONFIG_FILES = {".mcp.json", ".claude.json", ".cursorrules", ".cursorignore"}
PROJECT_INSTRUCTION_FILES = {"agents.md", "claude.md", "claude.local.md"}
REVIEW_INPUT_FILES = {"review-brief.md", "review.diff"}
class SnapshotError(RuntimeError):
    """Base error for preparing a safe reviewer snapshot."""


class SensitiveContextError(SnapshotError):
    """Raised when an explicit context path appears secret-bearing."""


class InvalidContextPathError(SnapshotError):
    """Raised when explicit context is outside its safe source boundary."""


class UnsupportedScopedFileError(SnapshotError):
    """Raised when review-scoped input cannot be copied without following it."""


class _RootedFinalSymlink(UnsupportedScopedFileError):
    """Internal signal for safely identified final-component symlinks."""


class _RootedSpecialFile(UnsupportedScopedFileError):
    """Internal signal for safely identified non-regular files."""


@dataclass(frozen=True)
class FilteredReviewPaths:
    diff_paths: tuple[str, ...]
    context_paths: tuple[str, ...]
    dropped: tuple[DroppedPath, ...] = field(repr=False)

    @property
    def skipped_sensitive_count(self) -> int:
        return sum(
            item.reason in {"sensitive", "rename-taint"}
            for item in self.dropped
        )

    @property
    def skipped_execution_config_count(self) -> int:
        return sum(item.reason == "execution-config" for item in self.dropped)

    @property
    def skipped_project_instruction_count(self) -> int:
        return sum(item.reason == "project-instruction" for item in self.dropped)


@dataclass
class Snapshot:
    root: Path = field(repr=False)
    reviewer_context_paths: tuple[str, ...] = ()
    coverage: CoverageReport = field(
        default_factory=lambda: CoverageReport((), (), ())
    )
    skipped_sensitive_count: int = 0
    skipped_execution_config_count: int = 0
    skipped_project_instruction_count: int = 0
    skipped_unsupported_count: int = 0
    skipped_ignored_count: int = 0
    skipped_excluded_count: int = 0
    _locked: bool = field(default=False, init=False, repr=False)

    def write_review_inputs(self, brief: str | bytes, diff: bytes) -> None:
        if self._locked:
            raise SnapshotError("snapshot is already read-only")
        brief_bytes = brief.encode("utf-8") if isinstance(brief, str) else brief
        write_failed = False
        try:
            _write_file(self.root, "review-brief.md", brief_bytes)
            _write_file(self.root, "review.diff", diff)
        except (OSError, TypeError, NotImplementedError):
            write_failed = True
        if write_failed:
            raise SnapshotError(
                "snapshot review inputs could not be written safely"
            ) from None

    def lock_read_only(self) -> None:
        if self._locked:
            return
        lock_failed = False
        try:
            files, directories = _snapshot_entries(self.root)
            for path in files:
                path.chmod(0o400, follow_symlinks=False)
            for path in sorted(
                directories, key=lambda item: len(item.parts), reverse=True
            ):
                path.chmod(0o500, follow_symlinks=False)
            self.root.chmod(0o500, follow_symlinks=False)
        except (OSError, TypeError, NotImplementedError):
            lock_failed = True
        if lock_failed:
            raise SnapshotError(
                "snapshot could not be locked read-only safely"
            ) from None
        self._locked = True


@dataclass(frozen=True, repr=False)
class WorktreeFingerprint:
    """Digests of one work tree, plus counts safe to show an operator.

    The counts are records in a ``git ls-files --others`` listing, not files:
    a nested Git repository is listed once as a directory marker regardless of
    how many files it contains. They are diagnostic only and never drive a
    safety decision.
    """

    _status_digest: bytes = field(repr=False)
    _unstaged_digest: bytes = field(repr=False)
    _staged_digest: bytes = field(repr=False)
    _untracked_digest: bytes = field(repr=False)
    untracked_record_count: int
    _ignored_digest: bytes = field(repr=False, default=b"")
    ignored_record_count: int = 0

    def __repr__(self) -> str:
        return (
            "WorktreeFingerprint("
            f"untracked_record_count={self.untracked_record_count}, "
            f"ignored_record_count={self.ignored_record_count})"
        )


@dataclass(frozen=True)
class FingerprintComparison:
    changed: bool
    changed_count: int
    changed_components: tuple[str, ...] = ()
    ignored_changed: bool = False


def _casefolded_parts(relative: str | PurePosixPath) -> tuple[str, ...]:
    return tuple(part.casefold() for part in PurePosixPath(relative).parts)


def is_sensitive_path(relative: str | PurePosixPath) -> bool:
    parts = _casefolded_parts(relative)
    return any(
        part in SECRET_DIRS
        or part in SECRET_NAMES
        or part.endswith(".env")
        or ".env." in part
        or part.endswith(SECRET_SUFFIXES)
        or any(part.startswith(prefix) for prefix in SECRET_NAMES)
        for part in parts
    )


def _is_execution_config_path(relative: str | PurePosixPath) -> bool:
    parts = _casefolded_parts(relative)
    return bool(
        parts
        and (
            any(part in EXECUTION_CONFIG_DIRS for part in parts)
            or parts[-1] in EXECUTION_CONFIG_FILES
        )
    )


def _is_project_instruction_path(relative: str | PurePosixPath) -> bool:
    parts = _casefolded_parts(relative)
    return bool(parts and parts[-1] in PROJECT_INSTRUCTION_FILES)


def _is_review_input_path(relative: str | PurePosixPath) -> bool:
    parts = _casefolded_parts(relative)
    return bool(parts and parts[0] in REVIEW_INPUT_FILES)


def filter_sensitive_review_paths(
    scope: ReviewScope,
    context_paths: Sequence[str | PurePosixPath],
) -> FilteredReviewPaths:
    rename_taint = _sensitive_rename_taint(scope)
    dropped: list[DroppedPath] = []
    dropped_keys: set[tuple[str, str]] = set()

    def filter_paths(
        paths: Sequence[str | PurePosixPath], *, allow_instructions: bool
    ) -> tuple[str, ...]:
        filtered: list[str] = []
        for raw_path in paths:
            path = PurePosixPath(raw_path).as_posix()
            reason = _scope_exclusion_reason(
                scope, path, scope.excluded_paths, rename_taint
            )
            if reason == "project-instruction" and allow_instructions:
                reason = None
            if reason is None:
                if path not in filtered:
                    filtered.append(path)
                continue
            key = (path, reason)
            if key not in dropped_keys:
                dropped_keys.add(key)
                dropped.append(DroppedPath(path, reason))
        return tuple(filtered)

    return FilteredReviewPaths(
        diff_paths=filter_paths(scope.changed_paths, allow_instructions=False),
        context_paths=filter_paths(context_paths, allow_instructions=True),
        dropped=tuple(dropped),
    )


def _sensitive_rename_taint(scope: ReviewScope) -> frozenset[str]:
    source_blobs = dict(scope.rename_source_blobs) or {
        path: None for path in scope.rename_source_paths
    }
    destination_blobs = dict(scope.rename_destination_blobs) or {
        path: None for path in scope.rename_destination_paths
    }
    sensitive_sources = {
        path for path in source_blobs if is_sensitive_path(path)
    }
    sensitive_destinations = {
        path for path in destination_blobs if is_sensitive_path(path)
    }
    tainted = set(sensitive_sources | sensitive_destinations)

    worktree_blob_ids: dict[str, frozenset[str]] = {}

    def blob_ids(path: str, oid: str | None) -> frozenset[str]:
        if oid is not None:
            return frozenset({oid})
        if scope.kind != "working_tree":
            return frozenset()
        if path in worktree_blob_ids:
            return worktree_blob_ids[path]
        try:
            content = _read_rooted_regular_file(
                scope.root, path, allow_missing=True
            )
        except UnsupportedScopedFileError:
            content = None
        if content is None:
            worktree_blob_ids[path] = frozenset()
            return worktree_blob_ids[path]
        header = f"blob {len(content)}\0".encode("ascii")
        computed = frozenset(
            {
                hashlib.sha1(header + content, usedforsecurity=False).hexdigest(),
                hashlib.sha256(header + content).hexdigest(),
            }
        )
        worktree_blob_ids[path] = computed
        return computed

    sensitive_source_oids = frozenset(
        oid
        for path in sensitive_sources
        for oid in blob_ids(path, source_blobs[path])
    )
    sensitive_destination_oids = frozenset(
        oid
        for path in sensitive_destinations
        for oid in blob_ids(path, destination_blobs[path])
    )
    if sensitive_sources:
        for path, oid in destination_blobs.items():
            candidate_oids = blob_ids(path, oid)
            if not candidate_oids or candidate_oids & sensitive_source_oids:
                tainted.add(path)
    if sensitive_destinations:
        for path, oid in source_blobs.items():
            candidate_oids = blob_ids(path, oid)
            if not candidate_oids or candidate_oids & sensitive_destination_oids:
                tainted.add(path)
    return frozenset(tainted)


def _git_result(repo: Path, *args: str, input_data: bytes | None = None):
    result = None
    workspace_failed = False
    try:
        with isolated_git_session() as disabled_hooks:
            result = run_git(
                repo,
                disabled_hooks,
                *args,
                input_data=input_data,
            )
    except (KeyboardInterrupt, SystemExit):
        raise
    except OSError:
        workspace_failed = True
    if workspace_failed:
        raise SnapshotError(
            "isolated Git workspace could not be prepared safely"
        ) from None
    return result


BLOB_BATCH_READ_TIMEOUT_SECONDS = 15.0


@contextmanager
def _blob_batch_reader(scope: ReviewScope) -> Iterator[Callable[[str], bytes]]:
    process: subprocess.Popen[bytes] | None = None
    body_failed = False
    cleanup_failed = False
    with isolated_git_session() as disabled_hooks:
        command = _git_command(
            disabled_hooks, "cat-file", "--batch"
        )
        try:
            process = subprocess.Popen(
                command,
                cwd=scope.root,
                env=_git_environment(),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                shell=False,
            )
        except OSError:
            raise SnapshotError("Git blob batch could not execute") from None
        assert process.stdin is not None
        assert process.stdout is not None

        def read_blob(oid: str) -> bytes:
            read_failed = False
            timed_out = False

            def expire() -> None:
                nonlocal timed_out
                timed_out = True
                process.kill()

            watchdog = threading.Timer(BLOB_BATCH_READ_TIMEOUT_SECONDS, expire)
            watchdog.start()
            try:
                process.stdin.write(oid.encode("ascii") + b"\n")
                process.stdin.flush()
                header = process.stdout.readline().rstrip(b"\n")
                fields = header.split(b" ")
                if len(fields) == 2 and fields[1] == b"missing":
                    raise SnapshotError("Git blob batch reported a missing object")
                if len(fields) != 3 or fields[1] != b"blob":
                    raise SnapshotError("Git blob batch returned malformed data")
                size = int(fields[2])
                if size < 0:
                    raise ValueError
                content = process.stdout.read(size)
                terminator = process.stdout.read(1)
                if len(content) != size or terminator != b"\n":
                    raise SnapshotError("Git blob batch returned truncated data")
                return content
            except SnapshotError:
                if timed_out:
                    raise SnapshotError("Git blob batch read timed out") from None
                raise
            except (OSError, ValueError, UnicodeError):
                read_failed = True
            finally:
                watchdog.cancel()
            if timed_out:
                raise SnapshotError("Git blob batch read timed out") from None
            if read_failed:
                raise SnapshotError("Git blob batch read failed") from None
            raise AssertionError("unreachable blob batch state")

        try:
            yield read_blob
        except BaseException:
            body_failed = True
            raise
        finally:
            try:
                process.stdin.close()
                process.wait(timeout=15.0)
            except (OSError, subprocess.TimeoutExpired):
                cleanup_failed = True
                process.kill()
                process.wait()
            finally:
                process.stdout.close()
            if not body_failed and (cleanup_failed or process.returncode != 0):
                raise SnapshotError("Git blob batch terminated unexpectedly") from None


def _git_read(repo: Path, *args: str):
    result = _git_result(repo, *args)
    if result.returncode != 0:
        raise SnapshotError("isolated Git read failed")
    return result


def _lexical_context_path(root: Path, raw_path: str | Path) -> tuple[Path, str]:
    supplied = Path(raw_path)
    if ".." in supplied.parts:
        raise InvalidContextPathError("context path is outside the repository")
    if supplied.is_absolute():
        absolute = Path(os.path.abspath(supplied))
        logical_root = next(
            (
                ancestor
                for ancestor in (absolute, *absolute.parents)
                if ancestor.resolve(strict=False) == root
            ),
            None,
        )
        if logical_root is None:
            raise InvalidContextPathError("context path is outside the repository")
        relative = absolute.relative_to(logical_root)
    else:
        relative = supplied
    absolute = root / relative
    normalized = relative.as_posix()
    if not normalized or normalized == ".":
        raise InvalidContextPathError("context path must identify a regular file")
    return absolute, normalized


def _lexical_revision_context_path(root: Path, raw_path: str | Path) -> str:
    supplied = Path(raw_path)
    if ".." in supplied.parts:
        raise InvalidContextPathError("context path is outside the repository")
    if supplied.is_absolute():
        absolute = Path(os.path.abspath(supplied))
        try:
            relative = absolute.relative_to(root)
        except ValueError as error:
            raise InvalidContextPathError(
                "context path is outside the repository"
            ) from error
    else:
        relative = supplied
    normalized = relative.as_posix()
    if not normalized or normalized == ".":
        raise InvalidContextPathError("context path must identify a regular file")
    return normalized


def _revision_blob_exists(scope: ReviewScope, relative: str) -> bool:
    result = _git_read(
        scope.root,
        "ls-tree",
        "-z",
        "--full-tree",
        scope.snapshot_revision,
        "--",
        f":(top,literal){relative}",
    )
    records = tuple(record for record in result.stdout.split(b"\0") if record)
    if len(records) != 1:
        return False
    metadata, separator, encoded_path = records[0].partition(b"\t")
    fields = metadata.split(b" ")
    return bool(
        separator
        and len(fields) == 3
        and fields[0] in (b"100644", b"100755")
        and fields[1] == b"blob"
        and os.fsdecode(encoded_path) == relative
    )


def resolve_context_paths(
    context: RepositoryContext,
    scope: ReviewScope,
    specs: Sequence[str | Path] = (),
    plans: Sequence[str | Path] = (),
    extra_contexts: Sequence[str | Path] = (),
) -> tuple[str, ...]:
    if context.root != scope.root:
        raise InvalidContextPathError("context repository does not match review scope")
    sensitive_rename_taint = _sensitive_rename_taint(scope)
    resolved: list[str] = []
    for raw_path in (*specs, *plans, *extra_contexts):
        if scope.kind == "working_tree":
            _, relative = _lexical_context_path(context.root, raw_path)
        else:
            relative = _lexical_revision_context_path(context.root, raw_path)
        if _is_review_input_path(relative):
            raise InvalidContextPathError("review input context is reserved")
        if is_sensitive_path(relative) or relative in sensitive_rename_taint:
            raise SensitiveContextError("sensitive context is not permitted")
        if _is_execution_config_path(relative):
            raise InvalidContextPathError("execution configuration is not permitted")
        if _matches_excluded_root(relative, scope.excluded_paths):
            raise InvalidContextPathError("generated output context is not permitted")
        if scope.kind == "working_tree":
            _validate_rooted_regular_file(context.root, relative)
        elif not _revision_blob_exists(scope, relative):
            raise InvalidContextPathError(
                "context is not a tracked blob at the snapshot revision"
            )
        if relative not in resolved:
            resolved.append(relative)
    return tuple(resolved)


def _snapshot_entries(root: Path) -> tuple[list[Path], list[Path]]:
    files: list[Path] = []
    directories: list[Path] = []
    walk_failed = False

    def record_walk_error(_: OSError) -> None:
        nonlocal walk_failed
        walk_failed = True

    try:
        for current_root, directory_names, file_names in os.walk(
            root,
            topdown=True,
            onerror=record_walk_error,
            followlinks=False,
        ):
            current = Path(current_root)
            for name in directory_names:
                directories.append(current / name)
            for name in file_names:
                files.append(current / name)
    except (KeyboardInterrupt, SystemExit):
        raise
    except OSError:
        walk_failed = True
    if walk_failed:
        raise SnapshotError(
            "snapshot tree could not be traversed safely"
        ) from None
    return files, directories


def _restore_snapshot_permissions(root: Path) -> None:
    if not root.exists():
        return
    root.chmod(0o700, follow_symlinks=False)
    files, directories = _snapshot_entries(root)
    for path in directories:
        path.chmod(0o700, follow_symlinks=False)
    for path in files:
        path.chmod(0o600, follow_symlinks=False)


def _sha256(content: bytes) -> bytes:
    return hashlib.sha256(content).digest()


def _hash_regular_file_without_following(root: Path, relative: str) -> bytes:
    digest = hashlib.sha256()
    read_failed = False
    with _open_rooted_regular_fd(root, relative) as descriptor:
        if descriptor is None:
            raise SnapshotError("worktree changed while fingerprinting")
        while True:
            try:
                chunk = os.read(descriptor, 1024 * 1024)
            except (KeyboardInterrupt, SystemExit):
                raise
            except OSError:
                read_failed = True
                break
            if not chunk:
                break
            digest.update(chunk)
    if read_failed:
        raise SnapshotError("worktree could not be fingerprinted safely") from None
    return digest.digest()


def _hash_rooted_symlink(root: Path, relative: str) -> bytes:
    _require_rooted_open_support(require_readlink=True)
    with _open_rooted_parent(root, relative) as (parent_fd, final_name):
        try:
            target = os.readlink(final_name, dir_fd=parent_fd)
        except (OSError, TypeError, NotImplementedError) as error:
            raise SnapshotError("worktree changed while fingerprinting") from error
    return _sha256(os.fsencode(target))


def _untracked_fingerprint(root: Path) -> tuple[bytes, int]:
    result = _git_read(root, "ls-files", "--others", "--exclude-standard", "-z")
    return _fingerprint_records(root, result.stdout)


def _ignored_fingerprint(root: Path) -> tuple[bytes, int]:
    result = _git_read(
        root, "ls-files", "--others", "--ignored", "--exclude-standard", "-z"
    )
    return _fingerprint_records(root, result.stdout)


def _fingerprint_records(root: Path, listing: bytes) -> tuple[bytes, int]:
    """Fingerprint one ``git ls-files --others`` listing.

    A nested Git repository is reported by Git as a single ``path/`` directory
    marker rather than as its contained files. Such a marker is recorded by
    path alone, without traversing into the foreign work tree, so it captures
    the directory's existence but not its contents.
    """
    records = sorted(path for path in listing.split(b"\0") if path)
    digest = hashlib.sha256()
    included_count = 0
    for encoded_relative in records:
        relative = os.fsdecode(encoded_relative)
        if encoded_relative.endswith(b"/"):
            _validate_tree_path(os.fsdecode(encoded_relative[:-1]))
            kind = b"directory-marker"
            content_digest = _sha256(b"")
        else:
            try:
                kind = b"file"
                content_digest = _hash_regular_file_without_following(root, relative)
            except _RootedFinalSymlink:
                kind = b"link"
                content_digest = _hash_rooted_symlink(root, relative)
            except _RootedSpecialFile:
                continue
        included_count += 1
        digest.update(len(encoded_relative).to_bytes(8, "big"))
        digest.update(encoded_relative)
        digest.update(kind)
        digest.update(content_digest)
    return digest.digest(), included_count


def fingerprint_worktree(root: str | Path) -> WorktreeFingerprint:
    repository = Path(root).resolve()
    status = _git_read(
        repository,
        "status",
        "--no-renames",
        "--porcelain=v2",
        "-z",
        "--untracked-files=all",
    ).stdout
    unstaged = _git_read(
        repository,
        "diff",
        "--binary",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        "--",
    ).stdout
    staged = _git_read(
        repository,
        "diff",
        "--binary",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        "--cached",
        "HEAD",
        "--",
    ).stdout
    untracked_digest, untracked_count = _untracked_fingerprint(repository)
    ignored_digest, ignored_count = _ignored_fingerprint(repository)
    return WorktreeFingerprint(
        _status_digest=_sha256(status),
        _unstaged_digest=_sha256(unstaged),
        _staged_digest=_sha256(staged),
        _untracked_digest=untracked_digest,
        untracked_record_count=untracked_count,
        _ignored_digest=ignored_digest,
        ignored_record_count=ignored_count,
    )


def compare_fingerprints(
    before: WorktreeFingerprint, after: WorktreeFingerprint
) -> FingerprintComparison:
    before_components = (
        before._status_digest,
        before._staged_digest,
        before._unstaged_digest,
        before._untracked_digest,
    )
    after_components = (
        after._status_digest,
        after._staged_digest,
        after._unstaged_digest,
        after._untracked_digest,
    )
    labels = ("status", "staged", "unstaged", "untracked")
    changed_components = tuple(
        label
        for label, left, right in zip(
            labels, before_components, after_components, strict=True
        )
        if left != right
    )
    return FingerprintComparison(
        changed=bool(changed_components),
        changed_count=len(changed_components),
        changed_components=changed_components,
        ignored_changed=before._ignored_digest != after._ignored_digest,
    )


def _validate_tree_path(relative: str) -> PurePosixPath:
    raw_parts = relative.split("/")
    path = PurePosixPath(relative)
    if (
        not relative
        or relative.startswith("/")
        or any(part in ("", ".", "..") for part in raw_parts)
        or any(ord(character) < 32 for character in relative)
        or path.is_absolute()
    ):
        raise SnapshotError("Git tree contains an unsafe path")
    return path


def _require_rooted_open_support(*, require_readlink: bool = False) -> None:
    supports_dir_fd = getattr(os, "supports_dir_fd", ())
    supported = (
        hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "O_DIRECTORY")
        and os.open in supports_dir_fd
    )
    if require_readlink:
        supported = supported and os.readlink in supports_dir_fd
    if not supported:
        raise UnsupportedScopedFileError(
            "platform cannot safely open repository-relative files"
        )


def _rooted_open_flags(*, directory: bool) -> int:
    flags = os.O_RDONLY | os.O_NOFOLLOW
    if directory:
        flags |= os.O_DIRECTORY
    else:
        flags |= getattr(os, "O_NONBLOCK", 0)
    flags |= getattr(os, "O_CLOEXEC", 0)
    return flags


@contextmanager
def _open_rooted_parent(
    root: Path, relative: str, *, allow_missing: bool = False
) -> Iterator[tuple[int | None, str]]:
    _require_rooted_open_support()
    parts = _validate_tree_path(relative).parts
    opened: list[int] = []
    try:
        try:
            current_fd = os.open(root, _rooted_open_flags(directory=True))
        except (OSError, TypeError, NotImplementedError) as error:
            raise UnsupportedScopedFileError(
                "repository root cannot be opened safely"
            ) from error
        opened.append(current_fd)
        missing = False
        for component in parts[:-1]:
            try:
                current_fd = os.open(
                    component,
                    _rooted_open_flags(directory=True),
                    dir_fd=current_fd,
                )
            except FileNotFoundError:
                if not allow_missing:
                    raise UnsupportedScopedFileError(
                        "repository-relative path cannot be opened safely"
                    ) from None
                missing = True
                break
            except (OSError, TypeError, NotImplementedError) as error:
                raise UnsupportedScopedFileError(
                    "repository-relative path cannot be opened safely"
                ) from error
            opened.append(current_fd)
        yield (None if missing else current_fd), parts[-1]
    finally:
        for descriptor in reversed(opened):
            try:
                os.close(descriptor)
            except OSError:
                pass


@contextmanager
def _open_rooted_regular_fd(
    root: Path, relative: str, *, allow_missing: bool = False
) -> Iterator[int | None]:
    with _open_rooted_parent(
        root, relative, allow_missing=allow_missing
    ) as (parent_fd, final_name):
        if parent_fd is None:
            yield None
            return
        try:
            descriptor = os.open(
                final_name,
                _rooted_open_flags(directory=False),
                dir_fd=parent_fd,
            )
        except FileNotFoundError:
            if allow_missing:
                yield None
                return
            raise UnsupportedScopedFileError(
                "repository-relative regular file is unavailable"
            ) from None
        except OSError as error:
            if error.errno == errno.ELOOP:
                raise _RootedFinalSymlink(
                    "repository-relative path is a symbolic link"
                ) from error
            raise UnsupportedScopedFileError(
                "repository-relative file cannot be opened safely"
            ) from error
        body_error: BaseException | None = None
        close_failed = False
        try:
            fstat_failed = False
            try:
                file_mode = os.fstat(descriptor).st_mode
            except (OSError, TypeError, NotImplementedError):
                fstat_failed = True
            if fstat_failed:
                raise UnsupportedScopedFileError(
                    "repository-relative file could not be inspected safely"
                ) from None
            if not stat.S_ISREG(file_mode):
                raise _RootedSpecialFile(
                    "repository-relative path is not a regular file"
                )
            try:
                yield descriptor
            except BaseException as error:
                body_error = error
        finally:
            try:
                os.close(descriptor)
            except OSError:
                close_failed = True
        if body_error is not None:
            raise body_error
        if close_failed:
            raise UnsupportedScopedFileError(
                "repository-relative file could not be closed safely"
            ) from None


def _read_rooted_regular_file(
    root: Path, relative: str, *, allow_missing: bool = False
) -> bytes | None:
    chunks: list[bytes] = []
    with _open_rooted_regular_fd(
        root, relative, allow_missing=allow_missing
    ) as descriptor:
        if descriptor is None:
            return None
        while True:
            try:
                chunk = os.read(descriptor, 1024 * 1024)
            except OSError as error:
                raise UnsupportedScopedFileError(
                    "repository-relative regular file cannot be read safely"
                ) from error
            if not chunk:
                break
            chunks.append(chunk)
    return b"".join(chunks)


def _validate_rooted_regular_file(root: Path, relative: str) -> None:
    with _open_rooted_regular_fd(root, relative):
        pass


def _write_file(root: Path, relative: str, content: bytes) -> None:
    path = _validate_tree_path(relative)
    destination = root.joinpath(*path.parts)
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    destination.write_bytes(content)
    destination.chmod(0o600, follow_symlinks=False)


def _remove_file(root: Path, relative: str) -> None:
    path = _validate_tree_path(relative)
    destination = root.joinpath(*path.parts)
    try:
        mode = destination.lstat().st_mode
    except FileNotFoundError:
        return
    if not stat.S_ISREG(mode):
        raise SnapshotError("snapshot destination is not a regular file")
    destination.unlink()
    parent = destination.parent
    while parent != root:
        try:
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent


def _matches_root(relative: str, roots: Sequence[str]) -> bool:
    return any(
        root == "." or relative == root or relative.startswith(f"{root}/")
        for root in roots
    )


def _matches_excluded_root(relative: str, roots: Sequence[str]) -> bool:
    relative_parts = _casefolded_parts(relative)
    for root in roots:
        root_parts = _casefolded_parts(root)
        if not root_parts or relative_parts[: len(root_parts)] == root_parts:
            return True
    return False


def _is_requested_scope_path(scope: ReviewScope, relative: str) -> bool:
    if scope.paths:
        return _matches_root(relative, scope.paths)
    return relative in scope.changed_paths


def _normalize_excluded_roots(
    scope: ReviewScope, excluded_roots: Sequence[str | Path]
) -> tuple[str, ...]:
    roots = [".git", ".agent-review", ".agent-review-input", *scope.excluded_paths]
    for raw_root in excluded_roots:
        supplied = PurePosixPath(raw_root)
        if supplied.is_absolute() or ".." in supplied.parts:
            raise SnapshotError("excluded root must be repository-relative")
        normalized = supplied.as_posix().rstrip("/")
        if not normalized or normalized == ".":
            raise SnapshotError("repository root cannot be excluded")
        if normalized not in roots:
            roots.append(normalized)
    return tuple(roots)


def _classify_excluded_path(
    relative: str,
    excluded_roots: Sequence[str],
    sensitive_rename_taint: frozenset[str] = frozenset(),
) -> str | None:
    if _is_review_input_path(relative):
        return "excluded"
    if _matches_excluded_root(relative, excluded_roots):
        return "excluded"
    if is_sensitive_path(relative):
        return "sensitive"
    if relative in sensitive_rename_taint:
        return "rename-taint"
    if _is_execution_config_path(relative):
        return "execution-config"
    if _is_project_instruction_path(relative):
        return "project-instruction"
    return None


def _scope_exclusion_reason(
    scope: ReviewScope,
    relative: str,
    excluded_roots: Sequence[str],
    sensitive_rename_taint: frozenset[str] = frozenset(),
) -> str | None:
    normalized = relative.rstrip("/")
    if any(
        normalized == path.rstrip("/")
        for path in scope.untracked_directory_paths
    ):
        return "unsupported"
    return _classify_excluded_path(
        relative, excluded_roots, sensitive_rename_taint
    )


def _tree_entries(scope: ReviewScope) -> tuple[tuple[str, str, str, str], ...]:
    result = _git_read(
        scope.root,
        "ls-tree",
        "-r",
        "-z",
        "--full-tree",
        scope.snapshot_revision,
    )
    entries: list[tuple[str, str, str, str]] = []
    for record in result.stdout.split(b"\0"):
        if not record:
            continue
        metadata, separator, encoded_path = record.partition(b"\t")
        fields = metadata.split(b" ")
        if not separator or len(fields) != 3:
            raise SnapshotError("Git returned malformed tree data")
        relative = os.fsdecode(encoded_path)
        _validate_tree_path(relative)
        entries.append(
            (
                fields[0].decode("ascii"),
                fields[1].decode("ascii"),
                fields[2].decode("ascii"),
                relative,
            )
        )
    return tuple(entries)


def _copy_blob(
    root: Path,
    oid: str,
    relative: str,
    read_blob: Callable[[str], bytes],
) -> None:
    _write_file(root, relative, read_blob(oid))


def _copy_worktree_file(scope: ReviewScope, root: Path, relative: str) -> None:
    content = _read_rooted_regular_file(
        scope.root, relative, allow_missing=True
    )
    if content is None:
        _remove_file(root, relative)
        return
    _write_file(root, relative, content)


def _ignored_paths(
    scope: ReviewScope, snapshot_root: Path, relatives: Sequence[str]
) -> set[str]:
    paths = tuple(dict.fromkeys(relatives))
    if not paths:
        return set()
    encoded = b"\0".join(os.fsencode(path) for path in paths) + b"\0"
    result = _git_result(
        scope.root,
        f"--work-tree={snapshot_root}",
        "check-ignore",
        "-z",
        "--stdin",
        input_data=encoded,
    )
    if result.returncode not in (0, 1):
        raise SnapshotError("isolated Git ignore check failed")
    return {
        os.fsdecode(path) for path in result.stdout.split(b"\0") if path
    }


def _remove_ignored_files(
    root: Path,
    ignored_paths: set[str],
    protected_paths: set[str],
) -> set[str]:
    """Delete ignored snapshot files and report which paths were withheld."""

    removed: set[str] = set()
    files, _ = _snapshot_entries(root)
    for path in files:
        relative = path.relative_to(root).as_posix()
        # Defensive only: review inputs are written after this runs, so nothing
        # matches today. The guard keeps a future reordering from unlinking them.
        if relative.startswith(".agent-review-input/"):
            continue
        if relative in protected_paths:
            continue
        if relative in ignored_paths:
            path.unlink()
            removed.add(relative)
    return removed


def _reject_ignored_contexts(
    ignored_paths: set[str], context_paths: Sequence[str]
) -> None:
    if any(relative in ignored_paths for relative in context_paths):
        raise InvalidContextPathError("ignored context is not permitted")


def _copy_instruction_context(
    scope: ReviewScope,
    root: Path,
    context_paths: Sequence[str],
    revision_contents: dict[str, bytes],
) -> dict[str, str]:
    instruction_paths = sorted(
        path for path in set(context_paths) if _is_project_instruction_path(path)
    )
    destinations = {
        relative: (
            ".agent-review-input/project-instructions/"
            f"{index:04d}.txt"
        )
        for index, relative in enumerate(instruction_paths, start=1)
    }
    for relative, destination in destinations.items():
        if scope.kind == "working_tree":
            content = _read_rooted_regular_file(scope.root, relative)
            if content is None:
                raise UnsupportedScopedFileError(
                    "project instruction context is unavailable"
                )
        else:
            content = revision_contents.get(relative)
            if content is None:
                raise InvalidContextPathError(
                    "project instruction is unavailable at the snapshot revision"
                )
        rendered_source = json.dumps(relative, ensure_ascii=True)
        label = f"Source path: {rendered_source}\n\n".encode("utf-8")
        _write_file(root, destination, label + content)
    return destinations


def _copy_regular_context(
    scope: ReviewScope, root: Path, context_paths: Sequence[str]
) -> None:
    if scope.kind != "working_tree":
        return
    for relative in context_paths:
        if _is_project_instruction_path(relative):
            continue
        _copy_worktree_file(scope, root, relative)


def _normalize_materialize_context(
    scope: ReviewScope,
    context_paths: Sequence[str | Path],
    excluded_roots: Sequence[str],
    sensitive_rename_taint: frozenset[str],
) -> tuple[str, ...]:
    normalized: list[str] = []
    for raw_path in context_paths:
        supplied = PurePosixPath(raw_path)
        if supplied.is_absolute():
            raise InvalidContextPathError(
                "context path must be normalized before materialization"
            )
        relative = _validate_tree_path(supplied.as_posix()).as_posix()
        if _is_review_input_path(relative):
            raise InvalidContextPathError("review input context is reserved")
        if is_sensitive_path(relative) or relative in sensitive_rename_taint:
            raise SensitiveContextError("sensitive context is not permitted")
        if _is_execution_config_path(relative) or _matches_excluded_root(
            relative, excluded_roots
        ):
            raise InvalidContextPathError("context path is not permitted")
        if scope.kind == "working_tree":
            _validate_rooted_regular_file(scope.root, relative)
        elif not _revision_blob_exists(scope, relative):
            raise InvalidContextPathError(
                "context is not a tracked blob at the snapshot revision"
            )
        if relative not in normalized:
            normalized.append(relative)
    return tuple(normalized)


def _raw_diff_contains_unsupported_link(output: bytes) -> bool:
    unsupported_modes = {b"120000", b"160000"}
    for record in output.split(b"\0"):
        if not record.startswith(b":"):
            continue
        fields = record.split(b" ")
        if len(fields) >= 2 and (
            fields[0][1:] in unsupported_modes or fields[1] in unsupported_modes
        ):
            return True
    return False


def _reject_unsupported_diff_layers(
    scope: ReviewScope,
    excluded_roots: Sequence[str],
    skipped: dict[str, set[str]],
    sensitive_rename_taint: frozenset[str],
) -> None:
    diff_paths: list[str] = []
    for relative in scope.changed_paths:
        category = _scope_exclusion_reason(
            scope, relative, excluded_roots, sensitive_rename_taint
        )
        if category is not None:
            skipped[category].add(relative)
        else:
            diff_paths.append(relative)
    if not diff_paths:
        return
    pathspecs = tuple(f":(top,literal){path}" for path in diff_paths)
    common = ("--raw", "-z", "--no-ext-diff", "--no-textconv", "--no-renames")
    if scope.kind == "working_tree":
        results = (
            _git_read(
                scope.root,
                "diff",
                *common,
                "--cached",
                "HEAD",
                "--",
                *pathspecs,
            ),
            _git_read(scope.root, "diff", *common, "--", *pathspecs),
        )
    elif scope.kind == "single_commit":
        results = (
            _git_read(
                scope.root,
                "diff-tree",
                "--root",
                "--first-parent",
                "-m",
                "-r",
                "--no-commit-id",
                *common,
                scope.snapshot_revision,
                "--",
                *pathspecs,
            ),
        )
    else:
        results = (
            _git_read(
                scope.root,
                "diff",
                *common,
                scope.diff_revision,
                "--",
                *pathspecs,
            ),
        )
    if any(_raw_diff_contains_unsupported_link(result.stdout) for result in results):
        raise UnsupportedScopedFileError(
            "review scope contains an unsupported link entry"
        )


def _reject_changed_review_inputs(scope: ReviewScope) -> None:
    if any(_is_review_input_path(path) for path in scope.changed_paths):
        raise SnapshotError("review scope contains a reserved review input path")


def _reject_symlink_scope_components(scope: ReviewScope) -> None:
    if scope.kind != "working_tree":
        return
    for relative in scope.paths:
        if relative == ".":
            continue
        current = scope.root
        for part in _validate_tree_path(relative).parts:
            current = current / part
            try:
                mode = current.lstat().st_mode
            except FileNotFoundError:
                break
            if stat.S_ISLNK(mode):
                raise UnsupportedScopedFileError(
                    "review path contains an unsupported symbolic link"
                )


@contextmanager
def materialize_snapshot(
    repo: str | Path,
    scope: ReviewScope,
    context_paths: Sequence[str | Path] = (),
    excluded_roots: Sequence[str | Path] = (),
) -> Iterator[Snapshot]:
    requested_root = Path(repo).resolve()
    if requested_root != scope.root:
        raise SnapshotError("snapshot repository does not match review scope")
    _require_rooted_open_support()
    _reject_changed_review_inputs(scope)
    _reject_symlink_scope_components(scope)
    roots = _normalize_excluded_roots(scope, excluded_roots)
    sensitive_rename_taint = _sensitive_rename_taint(scope)
    normalized_context = _normalize_materialize_context(
        scope, context_paths, roots, sensitive_rename_taint
    )
    skipped: dict[str, set[str]] = {
        "sensitive": set(),
        "rename-taint": set(),
        "execution-config": set(),
        "project-instruction": set(),
        "unsupported": set(),
        "gitignored": set(),
        "excluded": set(),
    }
    _reject_unsupported_diff_layers(
        scope, roots, skipped, sensitive_rename_taint
    )
    with tempfile.TemporaryDirectory(prefix="agent-review-") as temp_dir:
        root = Path(temp_dir)
        try:
            base_paths: set[str] = set()
            revision_instruction_contents: dict[str, bytes] = {}
            with _blob_batch_reader(scope) as read_blob:
                for mode, object_type, oid, relative in _tree_entries(scope):
                    base_paths.add(relative)
                    if (
                        scope.kind != "working_tree"
                        and relative in normalized_context
                        and _is_project_instruction_path(relative)
                        and object_type == "blob"
                        and mode in ("100644", "100755")
                    ):
                        revision_instruction_contents[relative] = read_blob(oid)
                    category = _classify_excluded_path(
                        relative, roots, sensitive_rename_taint
                    )
                    if category is not None:
                        skipped[category].add(relative)
                        continue
                    if mode == "120000" or object_type != "blob" or mode not in (
                        "100644",
                        "100755",
                    ):
                        if _is_requested_scope_path(scope, relative):
                            raise UnsupportedScopedFileError(
                                "review scope contains an unsupported file type"
                            )
                        skipped["unsupported"].add(relative)
                        continue
                    _copy_blob(root, oid, relative, read_blob)

            # Only working-tree snapshots copy index-backed files, so the
            # listing stays out of revision scopes.
            indexed_paths: set[str] = set()
            if scope.kind == "working_tree":
                indexed = _git_read(scope.root, "ls-files", "--cached", "-z")
                indexed_paths = {
                    os.fsdecode(path)
                    for path in indexed.stdout.split(b"\0")
                    if path
                }
                untracked = _git_read(
                    scope.root,
                    "ls-files",
                    "--others",
                    "--exclude-standard",
                    "-z",
                )
                untracked_paths = {
                    os.fsdecode(path)
                    for path in untracked.stdout.split(b"\0")
                    if path
                }
                for relative in scope.changed_paths:
                    category = _scope_exclusion_reason(
                        scope, relative, roots, sensitive_rename_taint
                    )
                    if category is not None:
                        skipped[category].add(relative)
                        if not relative.endswith("/"):
                            _remove_file(root, relative)
                        continue
                    if (
                        relative not in base_paths
                        and relative not in untracked_paths
                        and relative not in indexed_paths
                    ):
                        raise SnapshotError(
                            "working-tree scope changed during snapshot preparation"
                        )
                    _copy_worktree_file(scope, root, relative)

            materialized_files, _ = _snapshot_entries(root)
            ignore_candidates = tuple(
                path.relative_to(root).as_posix() for path in materialized_files
            ) + tuple(normalized_context)
            ignored_paths = _ignored_paths(scope, root, ignore_candidates)
            _reject_ignored_contexts(ignored_paths, normalized_context)
            skipped["gitignored"].update(
                _remove_ignored_files(
                    root,
                    ignored_paths,
                    base_paths | indexed_paths,
                )
            )
            _copy_regular_context(scope, root, normalized_context)
            instruction_destinations = _copy_instruction_context(
                scope,
                root,
                normalized_context,
                revision_instruction_contents,
            )
            materialized = Snapshot(
                root=root,
                reviewer_context_paths=tuple(
                    instruction_destinations.get(relative, relative)
                    for relative in normalized_context
                ),
                coverage=_coverage_report(scope, skipped),
                skipped_sensitive_count=len(
                    skipped["sensitive"] | skipped["rename-taint"]
                ),
                skipped_execution_config_count=len(skipped["execution-config"]),
                skipped_project_instruction_count=len(
                    skipped["project-instruction"]
                ),
                skipped_unsupported_count=len(skipped["unsupported"]),
                skipped_ignored_count=len(skipped["gitignored"]),
                skipped_excluded_count=len(skipped["excluded"]),
            )
            yield materialized
        finally:
            _restore_snapshot_permissions(root)


def _coverage_report(
    scope: ReviewScope, skipped: dict[str, set[str]]
) -> CoverageReport:
    def coverage_path(path: str) -> str:
        return path[:-1] if path.endswith("/") else path

    dropped_by_path: dict[str, str] = {}
    requested = tuple(scope.changed_paths)
    requested_set = set(requested)
    for reason, paths in skipped.items():
        for path in paths & requested_set:
            dropped_by_path.setdefault(path, reason)
    return CoverageReport(
        requested_paths=tuple(coverage_path(path) for path in requested),
        reviewed_paths=tuple(
            coverage_path(path)
            for path in requested
            if path not in dropped_by_path
        ),
        dropped=tuple(
            DroppedPath(coverage_path(path), dropped_by_path[path])
            for path in requested
            if path in dropped_by_path
        ),
    )
