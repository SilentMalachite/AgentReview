from collections.abc import Sequence
from dataclasses import dataclass, field
import os
from pathlib import Path, PurePosixPath
import subprocess
import tempfile


class GitContextError(RuntimeError):
    """Base error for safe Git repository inspection."""


class NotGitRepository(GitContextError):
    """Raised when the requested path is not inside a Git work tree."""


class GitCommandError(GitContextError):
    """Raised when an isolated Git read fails."""


class ReviewRangeUnavailable(GitContextError):
    """Raised when no commit-based review range can be established."""


class InvalidReviewRange(GitContextError):
    """Raised when an explicit range is not one supported safe form."""


class InvalidReviewPath(GitContextError):
    """Raised when a requested path is outside the safe review scope."""


@dataclass(frozen=True)
class GitResult:
    args: tuple[str, ...]
    returncode: int
    stdout: bytes
    stderr: bytes


@dataclass(frozen=True)
class RepositoryStatus:
    staged_paths: tuple[str, ...]
    unstaged_paths: tuple[str, ...]
    untracked_paths: tuple[str, ...]

    @property
    def is_dirty(self) -> bool:
        return bool(self.staged_paths or self.unstaged_paths or self.untracked_paths)


@dataclass(frozen=True)
class RepositoryContext:
    root: Path
    status: RepositoryStatus


@dataclass(frozen=True)
class ReviewScope:
    root: Path
    kind: str
    label: str
    snapshot_revision: str
    changed_paths: tuple[str, ...]
    paths: tuple[str, ...]
    range_spec: str
    diff_revision: str
    excluded_paths: tuple[str, ...] = (".agent-review",)
    rename_source_paths: tuple[str, ...] = field(default=(), repr=False)
    rename_destination_paths: tuple[str, ...] = field(default=(), repr=False)


def run_git(
    repo: Path,
    disabled_hooks: Path,
    *args: str,
    timeout: float = 15.0,
) -> GitResult:
    command = [
        "git",
        "--no-pager",
        "--no-optional-locks",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.untrackedCache=false",
        "-c",
        f"core.hooksPath={disabled_hooks}",
        "-c",
        "submodule.recurse=false",
        *args,
    ]
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(
        {
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_ATTR_NOSYSTEM": "1",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_PAGER": "cat",
            "LC_ALL": "C",
        }
    )
    try:
        completed = subprocess.run(
            command,
            cwd=repo,
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=timeout,
            env=env,
        )
    except subprocess.TimeoutExpired:
        raise GitCommandError("isolated Git command timed out") from None
    except OSError:
        raise GitCommandError("isolated Git command could not execute") from None
    return GitResult(
        args=tuple(command),
        returncode=completed.returncode,
        stdout=completed.stdout,
        stderr=completed.stderr,
    )


def _command_error(result: GitResult) -> GitCommandError:
    return GitCommandError(
        f"Git command {result.args!r} failed with exit code {result.returncode}"
    )


def _parse_status(output: bytes) -> RepositoryStatus:
    staged: set[str] = set()
    unstaged: set[str] = set()
    untracked: set[str] = set()
    records = output.split(b"\0")
    index = 0
    while index < len(records):
        record = records[index]
        index += 1
        if not record:
            continue
        kind = record[:1]
        if kind == b"?":
            untracked.add(os.fsdecode(record[2:]))
            continue
        if kind not in (b"1", b"2", b"u"):
            continue
        xy = record[2:4]
        if kind == b"1":
            fields = record.split(b" ", 8)
            path = fields[8]
            paths = (path,)
        elif kind == b"2":
            fields = record.split(b" ", 9)
            path = fields[9]
            original_path = records[index]
            index += 1
            paths = (path, original_path)
        else:
            fields = record.split(b" ", 10)
            path = fields[10]
            paths = (path,)
        if xy[:1] != b".":
            staged.update(os.fsdecode(item) for item in paths)
        if xy[1:] != b".":
            unstaged.update(os.fsdecode(item) for item in paths)
    return RepositoryStatus(
        staged_paths=tuple(sorted(staged)),
        unstaged_paths=tuple(sorted(unstaged)),
        untracked_paths=tuple(sorted(untracked)),
    )


def inspect_repository(repo: Path) -> RepositoryContext:
    requested = Path(repo).resolve()
    with tempfile.TemporaryDirectory(prefix="agent-review-hooks-") as temp_dir:
        disabled_hooks = Path(temp_dir) / "disabled"
        root_result = run_git(
            requested,
            disabled_hooks,
            "rev-parse",
            "--show-toplevel",
        )
        if root_result.returncode != 0:
            raise NotGitRepository(
                f"Git command {root_result.args!r} failed with exit code "
                f"{root_result.returncode}"
            )
        root = Path(os.fsdecode(root_result.stdout.rstrip(b"\r\n"))).resolve()
        status_result = run_git(
            root,
            disabled_hooks,
            "status",
            "--no-renames",
            "--porcelain=v2",
            "-z",
            "--untracked-files=all",
        )
    if status_result.returncode != 0:
        raise _command_error(status_result)
    return RepositoryContext(root=root, status=_parse_status(status_result.stdout))


def _isolated_git(repo: Path, *args: str) -> GitResult:
    with tempfile.TemporaryDirectory(prefix="agent-review-hooks-") as temp_dir:
        return run_git(repo, Path(temp_dir) / "disabled", *args)


def _try_resolve_commit(repo: Path, revision: str) -> str | None:
    result = _isolated_git(
        repo,
        "rev-parse",
        "--verify",
        "--end-of-options",
        f"{revision}^{{commit}}",
    )
    if result.returncode != 0:
        return None
    return result.stdout.strip().decode("ascii")


def _git_pathspecs(
    included_paths: tuple[str, ...], excluded_paths: tuple[str, ...]
) -> tuple[str, ...]:
    included = (
        tuple(f":(top,literal){path}" for path in included_paths)
        if included_paths
        else (".",)
    )
    excluded = tuple(
        f":(top,exclude,icase,literal){path}" for path in excluded_paths
    )
    return included + excluded


def _matches_path_root(path: str, root: str) -> bool:
    return root == "." or path == root or path.startswith(f"{root}/")


def _matches_excluded_path(path: str, root: str) -> bool:
    path_parts = tuple(part.casefold() for part in PurePosixPath(path).parts)
    root_parts = tuple(part.casefold() for part in PurePosixPath(root).parts)
    return not root_parts or path_parts[: len(root_parts)] == root_parts


def _changed_paths(
    repo: Path,
    kind: str,
    range_spec: str,
    included_paths: tuple[str, ...] = (),
    excluded_paths: tuple[str, ...] = (".agent-review",),
) -> tuple[str, ...]:
    pathspecs = _git_pathspecs(included_paths, excluded_paths)
    if kind == "single_commit":
        result = _isolated_git(
            repo,
            "show",
            "--format=",
            "--first-parent",
            "-m",
            "--name-only",
            "-z",
            "--no-renames",
            "--no-ext-diff",
            "--no-textconv",
            range_spec,
            "--",
            *pathspecs,
        )
    else:
        result = _isolated_git(
            repo,
            "diff",
            "--name-only",
            "-z",
            "--no-renames",
            "--no-ext-diff",
            "--no-textconv",
            range_spec,
            "--",
            *pathspecs,
        )
    if result.returncode != 0:
        raise _command_error(result)
    return tuple(
        sorted(os.fsdecode(path) for path in result.stdout.split(b"\0") if path)
    )


def _raw_rename_endpoints(
    output: bytes,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return directional endpoints from a --raw -z diff without inference."""

    records = output.split(b"\0")
    sources: set[str] = set()
    destinations: set[str] = set()
    index = 0
    while index < len(records):
        metadata = records[index]
        index += 1
        if not metadata:
            continue
        fields = metadata.split(b" ")
        if (
            len(fields) != 5
            or not fields[0].startswith(b":")
            or len(fields[0]) != 7
            or len(fields[1]) != 6
            or fields[4] not in {b"A", b"D", b"M", b"T"}
            or index >= len(records)
            or not records[index]
        ):
            raise GitCommandError("Git returned malformed raw diff data")
        path = records[index]
        index += 1
        relative = os.fsdecode(path)
        if fields[4] == b"D":
            sources.add(relative)
        else:
            destinations.add(relative)
    return tuple(sorted(sources)), tuple(sorted(destinations))


def _raw_diff_result(repo: Path, *args: str) -> GitResult:
    result = _isolated_git(repo, *args)
    if result.returncode != 0:
        raise _command_error(result)
    return result


def _revision_rename_candidate_paths(
    repo: Path,
    kind: str,
    diff_revision: str,
    excluded_paths: tuple[str, ...],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    pathspecs = _git_pathspecs((), excluded_paths)
    common = (
        "--raw",
        "-z",
        "--no-renames",
        "--no-ext-diff",
        "--no-textconv",
    )
    if kind == "single_commit":
        result = _raw_diff_result(
            repo,
            "show",
            "--format=",
            "--first-parent",
            "-m",
            *common,
            diff_revision,
            "--",
            *pathspecs,
        )
    else:
        result = _raw_diff_result(
            repo,
            "diff",
            *common,
            diff_revision,
            "--",
            *pathspecs,
        )
    return _raw_rename_endpoints(result.stdout)


def _working_tree_rename_candidate_paths(
    context: RepositoryContext,
    excluded_paths: tuple[str, ...],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    pathspecs = _git_pathspecs((), excluded_paths)
    common = (
        "--raw",
        "-z",
        "--no-renames",
        "--no-ext-diff",
        "--no-textconv",
    )
    staged = _raw_diff_result(
        context.root,
        "diff",
        *common,
        "--cached",
        "HEAD",
        "--",
        *pathspecs,
    )
    unstaged = _raw_diff_result(
        context.root,
        "diff",
        *common,
        "--",
        *pathspecs,
    )
    staged_sources, staged_destinations = _raw_rename_endpoints(staged.stdout)
    unstaged_sources, unstaged_destinations = _raw_rename_endpoints(
        unstaged.stdout
    )
    sources = set(staged_sources)
    sources.update(unstaged_sources)
    destinations = set(staged_destinations)
    destinations.update(unstaged_destinations)
    destinations.update(
        _filter_paths(context.status.untracked_paths, (), excluded_paths)
    )
    return tuple(sorted(sources)), tuple(sorted(destinations))


def _parse_explicit_range(review_range: str) -> tuple[str, tuple[str, ...]]:
    if "..." in review_range:
        if review_range.count("...") != 1:
            raise InvalidReviewRange("explicit range must contain one range operator")
        left, right = review_range.split("...", 1)
        kind = "three_dot"
    elif ".." in review_range:
        if review_range.count("..") != 1:
            raise InvalidReviewRange("explicit range must contain one range operator")
        left, right = review_range.split("..", 1)
        kind = "two_dot"
    else:
        left, right = review_range, None
        kind = "single_commit"
    revisions = (left,) if right is None else (left, right)
    for revision in revisions:
        if (
            not revision
            or revision.startswith("-")
            or revision.startswith(".")
            or revision.endswith(".")
            or any(character.isspace() for character in revision)
            or ":" in revision
            or "@{" in revision
            or revision.endswith(("^@", "^!"))
            or "^-" in revision
            or ".." in revision
            or "\0" in revision
        ):
            raise InvalidReviewRange("unsupported explicit Git revision")
    return kind, revisions


def _output_exclusions(root: Path, output_dir: str | Path | None) -> tuple[str, ...]:
    exclusions = [".agent-review"]
    if output_dir is not None:
        output_path = Path(output_dir)

        def add_relative(relative: Path) -> None:
            normalized = relative.as_posix()
            if normalized == ".":
                raise InvalidReviewPath("output directory cannot be the repository root")
            if normalized not in exclusions:
                exclusions.append(normalized)

        if ".." not in output_path.parts:
            if output_path.is_absolute():
                lexical = Path(os.path.abspath(output_path))
                logical_root = next(
                    (
                        ancestor
                        for ancestor in (lexical, *lexical.parents)
                        if ancestor.resolve(strict=False) == root
                    ),
                    None,
                )
                if logical_root is not None:
                    add_relative(lexical.relative_to(logical_root))
            else:
                add_relative(output_path)

        candidate = output_path if output_path.is_absolute() else root / output_path
        resolved = candidate.resolve()
        try:
            relative = resolved.relative_to(root)
        except ValueError:
            pass
        else:
            add_relative(relative)
    return tuple(exclusions)


def _normalize_review_paths(
    root: Path,
    paths: Sequence[str | Path],
    exclusions: tuple[str, ...],
) -> tuple[str, ...]:
    normalized_paths: list[str] = []
    for raw_path in paths:
        supplied = Path(raw_path)
        if ".." in supplied.parts:
            raise InvalidReviewPath(f"review path {str(raw_path)!r} contains '..'")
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
                raise InvalidReviewPath(
                    f"review path {str(raw_path)!r} is outside the repository"
                )
            relative = absolute.relative_to(logical_root)
        else:
            relative = supplied
        candidate = root / relative
        if not candidate.exists() and not candidate.is_symlink():
            raise InvalidReviewPath(f"review path {str(raw_path)!r} does not exist")
        normalized = relative.as_posix()
        if any(_matches_excluded_path(normalized, excluded) for excluded in exclusions):
            raise InvalidReviewPath(
                f"review path {str(raw_path)!r} is an excluded output path"
            )
        if normalized not in normalized_paths:
            normalized_paths.append(normalized)
    return tuple(normalized_paths)


def _filter_paths(
    changed_paths: Sequence[str],
    included_paths: tuple[str, ...],
    excluded_paths: tuple[str, ...],
) -> tuple[str, ...]:
    return tuple(
        sorted(
            path
            for path in changed_paths
            if (
                not included_paths
                or any(_matches_path_root(path, item) for item in included_paths)
            )
            and not any(
                _matches_excluded_path(path, item) for item in excluded_paths
            )
        )
    )


def _normalize_diff_paths(
    scope: ReviewScope,
    included_paths: Sequence[str | Path],
) -> tuple[str, ...]:
    normalized_paths: list[str] = []
    for raw_path in included_paths:
        supplied = Path(raw_path)
        if supplied.is_absolute() or ".." in supplied.parts:
            raise InvalidReviewPath(
                f"diff path {str(raw_path)!r} must be repository-relative"
            )
        normalized = supplied.as_posix().rstrip("/")
        if not normalized or normalized == ".":
            raise InvalidReviewPath(f"diff path {str(raw_path)!r} is not a file")
        if any(
            _matches_excluded_path(normalized, excluded)
            for excluded in scope.excluded_paths
        ):
            raise InvalidReviewPath(
                f"diff path {str(raw_path)!r} is an excluded output path"
            )
        if normalized not in scope.changed_paths:
            raise InvalidReviewPath(
                f"diff path {str(raw_path)!r} is outside changed paths"
            )
        if scope.paths and not any(
            _matches_path_root(normalized, allowed) for allowed in scope.paths
        ):
            raise InvalidReviewPath(
                f"diff path {str(raw_path)!r} is outside the explicit path filter"
            )
        if normalized not in normalized_paths:
            normalized_paths.append(normalized)
    return tuple(normalized_paths)


def resolve_scope(
    context: RepositoryContext,
    explicit_range: str | None = None,
    paths: Sequence[str | Path] = (),
    output_dir: str | Path | None = None,
) -> ReviewScope:
    exclusions = _output_exclusions(context.root, output_dir)
    normalized_paths = _normalize_review_paths(context.root, paths, exclusions)
    if explicit_range is not None:
        kind, revisions = _parse_explicit_range(explicit_range)
        resolved_revisions = tuple(
            _try_resolve_commit(context.root, revision) for revision in revisions
        )
        if any(revision is None for revision in resolved_revisions):
            raise InvalidReviewRange("explicit range does not resolve to commits")
        resolved = tuple(
            revision for revision in resolved_revisions if revision is not None
        )
        snapshot_revision = resolved[-1]
        if kind == "single_commit":
            diff_revision = snapshot_revision
        else:
            separator = "..." if kind == "three_dot" else ".."
            diff_revision = f"{resolved[0]}{separator}{resolved[1]}"
        rename_sources, rename_destinations = _revision_rename_candidate_paths(
            context.root, kind, diff_revision, exclusions
        )
        return ReviewScope(
            root=context.root,
            kind=kind,
            label=explicit_range,
            snapshot_revision=snapshot_revision,
            changed_paths=_changed_paths(
                context.root,
                kind,
                diff_revision,
                normalized_paths,
                exclusions,
            ),
            paths=normalized_paths,
            range_spec=explicit_range,
            diff_revision=diff_revision,
            excluded_paths=exclusions,
            rename_source_paths=rename_sources,
            rename_destination_paths=rename_destinations,
        )
    head = _try_resolve_commit(context.root, "HEAD")
    if head is None:
        raise ReviewRangeUnavailable("repository has no commits; review range unavailable")
    if context.status.is_dirty:
        changed_paths = tuple(
            sorted(
                set(context.status.staged_paths)
                | set(context.status.unstaged_paths)
                | set(context.status.untracked_paths)
            )
        )
        changed_paths = _filter_paths(changed_paths, normalized_paths, exclusions)
        rename_sources, rename_destinations = _working_tree_rename_candidate_paths(
            context, exclusions
        )
        return ReviewScope(
            root=context.root,
            kind="working_tree",
            label="working-tree:HEAD",
            snapshot_revision=head,
            changed_paths=changed_paths,
            paths=normalized_paths,
            range_spec="HEAD",
            diff_revision=head,
            excluded_paths=exclusions,
            rename_source_paths=rename_sources,
            rename_destination_paths=rename_destinations,
        )

    upstream = _try_resolve_commit(context.root, "@{upstream}")
    if upstream is not None:
        ahead_result = _isolated_git(
            context.root, "rev-list", "--count", f"{upstream}..{head}"
        )
        if ahead_result.returncode != 0:
            raise _command_error(ahead_result)
        if int(ahead_result.stdout.strip()) > 0:
            range_spec = "@{upstream}...HEAD"
            diff_revision = f"{upstream}...{head}"
            rename_sources, rename_destinations = (
                _revision_rename_candidate_paths(
                    context.root, "three_dot", diff_revision, exclusions
                )
            )
            return ReviewScope(
                root=context.root,
                kind="three_dot",
                label=range_spec,
                snapshot_revision=head,
                changed_paths=_changed_paths(
                    context.root,
                    "three_dot",
                    diff_revision,
                    normalized_paths,
                    exclusions,
                ),
                paths=normalized_paths,
                range_spec=range_spec,
                diff_revision=diff_revision,
                excluded_paths=exclusions,
                rename_source_paths=rename_sources,
                rename_destination_paths=rename_destinations,
            )

    previous = _try_resolve_commit(context.root, "HEAD^")
    if previous is not None:
        range_spec = "HEAD^..HEAD"
        diff_revision = f"{previous}..{head}"
        rename_sources, rename_destinations = _revision_rename_candidate_paths(
            context.root, "two_dot", diff_revision, exclusions
        )
        return ReviewScope(
            root=context.root,
            kind="two_dot",
            label=range_spec,
            snapshot_revision=head,
            changed_paths=_changed_paths(
                context.root,
                "two_dot",
                diff_revision,
                normalized_paths,
                exclusions,
            ),
            paths=normalized_paths,
            range_spec=range_spec,
            diff_revision=diff_revision,
            excluded_paths=exclusions,
            rename_source_paths=rename_sources,
            rename_destination_paths=rename_destinations,
        )

    rename_sources, rename_destinations = _revision_rename_candidate_paths(
        context.root, "single_commit", head, exclusions
    )
    return ReviewScope(
        root=context.root,
        kind="single_commit",
        label="HEAD",
        snapshot_revision=head,
        changed_paths=_changed_paths(
            context.root,
            "single_commit",
            head,
            normalized_paths,
            exclusions,
        ),
        paths=normalized_paths,
        range_spec="HEAD",
        diff_revision=head,
        excluded_paths=exclusions,
        rename_source_paths=rename_sources,
        rename_destination_paths=rename_destinations,
    )


def build_diff(
    scope: ReviewScope,
    included_paths: Sequence[str | Path],
) -> bytes:
    diff_paths = _normalize_diff_paths(scope, included_paths)
    if not diff_paths:
        return b""
    pathspecs = _git_pathspecs(diff_paths, scope.excluded_paths)
    if scope.kind == "working_tree":
        staged_result = _isolated_git(
            scope.root,
            "diff",
            "--binary",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            "--cached",
            "HEAD",
            "--",
            *pathspecs,
        )
        if staged_result.returncode != 0:
            raise _command_error(staged_result)
        unstaged_result = _isolated_git(
            scope.root,
            "diff",
            "--binary",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            "--",
            *pathspecs,
        )
        if unstaged_result.returncode != 0:
            raise _command_error(unstaged_result)
        return (
            b"=== AgentReview staged changes (HEAD -> index) ===\n"
            + staged_result.stdout
            + b"=== AgentReview unstaged changes (index -> working tree) ===\n"
            + unstaged_result.stdout
        )
    if scope.kind == "single_commit":
        result = _isolated_git(
            scope.root,
            "show",
            "--format=",
            "--first-parent",
            "-m",
            "--binary",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            scope.diff_revision,
            "--",
            *pathspecs,
        )
    elif scope.kind in ("two_dot", "three_dot"):
        result = _isolated_git(
            scope.root,
            "diff",
            "--binary",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            scope.diff_revision,
            "--",
            *pathspecs,
        )
    else:
        raise ReviewRangeUnavailable(f"unsupported review scope kind {scope.kind!r}")
    if result.returncode != 0:
        raise _command_error(result)
    return result.stdout
