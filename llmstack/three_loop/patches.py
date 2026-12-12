"""Bounded source snapshots and exact, transactional L1 edits; no model calls.

Line numbers refer to the bundled original, including its original line endings.
Replacement text is literal: this module never normalizes or adds newlines.
The caller owns the workspace operation lock and checks native completion and
protected-file integrity independently. A failed rollback requires escalation.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat
import uuid


MAX_FILES = 12
MAX_SOURCE_CHARS = 60_000
MAX_EDITS = 16
MAX_REPLACEMENT_CHARS = 30_000
MAX_SUMMARY_CHARS = 4_000
MAX_RESPONSE_CHARS = 240_000


class PatchError(ValueError):
    def __init__(self, message, *, rollback_failed=False):
        super().__init__(message)
        self.rollback_failed = rollback_failed


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _relative(value):
    if not isinstance(value, str) or not value or "\\" in value or "\0" in value:
        raise PatchError("Source paths must be canonical relative POSIX file paths.")
    path = PurePosixPath(value)
    if path.is_absolute() or path.as_posix() != value or not path.parts or any(
        part.startswith(".") for part in path.parts
    ):
        raise PatchError("Hidden, traversing or noncanonical source paths are refused.")
    return value


@dataclass(frozen=True)
class _Source:
    path: str
    data: bytes
    sha256: str
    lines: tuple[str, ...]
    mode: int


@dataclass(frozen=True)
class SourceBundle:
    workspace: Path
    workspace_identity: tuple[int, int]
    files: tuple[_Source, ...]
    protected_paths: frozenset[str]
    source_chars: int

    @property
    def prompt_sources(self):
        """Fresh JSON-safe data; callers cannot mutate the trusted snapshot."""
        return [{"path": source.path, "sha256": source.sha256,
                 "numbered_lines": [[number, line] for number, line in enumerate(source.lines, 1)]}
                for source in self.files]


@contextmanager
def _parent(bundle, relative):
    """Pin directories with no-follow descriptors through read and replacement."""
    descriptors = []
    try:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        current = os.open(bundle.workspace, flags)
        descriptors.append(current)
        info = os.fstat(current)
        if (info.st_dev, info.st_ino) != bundle.workspace_identity:
            raise PatchError("The source workspace changed since bundling.")
        parts = PurePosixPath(relative).parts
        for part in parts[:-1]:
            current = os.open(part, flags, dir_fd=current)
            descriptors.append(current)
        yield current, parts[-1]
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def _read(parent, name):
    descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise PatchError("Source bundles and edits require regular files.")
        # A UTF-8 scalar uses at most four bytes. Bound reads before decoding.
        if info.st_size > MAX_SOURCE_CHARS * 4:
            raise PatchError("Source file exceeds the source bundle limit.")
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            data = stream.read(MAX_SOURCE_CHARS * 4 + 1)
        if len(data) > MAX_SOURCE_CHARS * 4:
            raise PatchError("Source file exceeds the source bundle limit.")
        return data, stat.S_IMODE(info.st_mode)
    finally:
        os.close(descriptor)


def bundle_sources(workspace, allowed_files, protected_files) -> SourceBundle:
    """Read only explicitly allowed existing files, excluding protected inputs."""
    try:
        root = Path(workspace).absolute()
        if root.resolve(strict=True) != root or not root.is_dir() or root.is_symlink():
            raise PatchError("Source workspace must be an existing nonsymlinked directory.")
        info = root.stat()
        if not isinstance(allowed_files, (list, tuple)) or not 1 <= len(allowed_files) <= MAX_FILES:
            raise PatchError("Source allowlist must contain between 1 and 12 files.")
        allowed = tuple(_relative(value) for value in allowed_files)
        if len(set(allowed)) != len(allowed):
            raise PatchError("Duplicate source allowlist entries are refused.")
        if not isinstance(protected_files, (list, tuple, set, frozenset)):
            raise PatchError("Protected files must be an explicit collection of paths.")
        protected = {"SPEC.md"}
        for value in protected_files:
            if not isinstance(value, (str, Path)):
                raise PatchError("Invalid protected file path.")
            path = Path(value)
            if path.is_absolute():
                try:
                    value = path.relative_to(root).as_posix()
                except ValueError as exc:
                    raise PatchError("Protected file paths must refer to the source workspace.") from exc
            else:
                value = path.as_posix()
            protected.add(_relative(value))
        if set(allowed) & protected:
            raise PatchError("Protected specification files cannot be patch sources or targets.")
        shell = SourceBundle(root, (info.st_dev, info.st_ino), (), frozenset(protected), 0)
        sources = []
        chars = 0
        for relative in allowed:
            with _parent(shell, relative) as (parent, name):
                data, mode = _read(parent, name)
            try:
                text = data.decode("utf-8", errors="strict")
            except UnicodeError as exc:
                raise PatchError("Source files must be valid UTF-8.") from exc
            chars += len(text)
            if chars > MAX_SOURCE_CHARS:
                raise PatchError("Combined source text exceeds 60000 characters.")
            sources.append(_Source(relative, data, _sha(data), tuple(text.splitlines(keepends=True)), mode))
        return SourceBundle(root, shell.workspace_identity, tuple(sources), shell.protected_paths, chars)
    except OSError as exc:
        raise PatchError(f"Source access refused ({type(exc).__name__}, errno={exc.errno}).") from exc


def _json(content):
    if not isinstance(content, str) or len(content) > MAX_RESPONSE_CHARS:
        raise PatchError("Patch response must be bounded JSON text.")

    def pairs(values):
        result = {}
        for key, value in values:
            if key in result:
                raise PatchError("Duplicate JSON keys are refused.")
            result[key] = value
        return result

    def constant(_value):
        raise PatchError("Nonfinite JSON numbers are refused.")

    try:
        value = json.loads(content, object_pairs_hook=pairs, parse_constant=constant)
    except (ValueError, RecursionError) as exc:
        if isinstance(exc, PatchError):
            raise
        raise PatchError("Patch response is not strict JSON.") from exc
    if not isinstance(value, dict) or set(value) != {"edits", "summary"}:
        raise PatchError("Patch response requires exactly edits and summary.")
    summary = value["summary"]
    if not isinstance(summary, str) or not summary.strip() or len(summary) > MAX_SUMMARY_CHARS:
        raise PatchError("Patch summary must be a nonempty bounded string.")
    try:
        summary.encode("utf-8")
    except UnicodeError as exc:
        raise PatchError("Patch summary must be valid UTF-8.") from exc
    if not isinstance(value["edits"], list) or not 1 <= len(value["edits"]) <= MAX_EDITS:
        raise PatchError("Patch response must contain between 1 and 16 edits.")
    return value


def _prepare(bundle, response):
    sources = {source.path: source for source in bundle.files}
    edits = {}
    chars = 0
    for edit in response["edits"]:
        if not isinstance(edit, dict) or set(edit) != {"path", "start_line", "end_line", "text"}:
            raise PatchError("Each edit requires exactly path, start_line, end_line and text.")
        relative = _relative(edit["path"])
        source = sources.get(relative)
        if source is None or relative in bundle.protected_paths:
            raise PatchError("Edit target is outside the bundled writable allowlist.")
        start, end = edit["start_line"], edit["end_line"]
        if type(start) is not int or type(end) is not int:
            raise PatchError("Edit line numbers must be integers, not booleans.")
        count = len(source.lines)
        if not (1 <= start <= count + 1 and start - 1 <= end <= count):
            raise PatchError("Edit line range is outside the original source.")
        text = edit["text"]
        if not isinstance(text, str):
            raise PatchError("Replacement text must be a string.")
        try:
            text.encode("utf-8")
        except UnicodeError as exc:
            raise PatchError("Replacement text must be valid UTF-8.") from exc
        chars += len(text)
        if chars > MAX_REPLACEMENT_CHARS:
            raise PatchError("Combined replacement text exceeds 30000 characters.")
        # Slice boundaries use original line indices; insertions have equal bounds.
        edits.setdefault(relative, []).append((start - 1, end, text))
    changed = {}
    for relative, operations in edits.items():
        source = sources[relative]
        cursor = 0
        previous = None
        pieces = []
        for start, end, text in sorted(operations):
            if start < cursor or previous == (start, end) or (
                previous is not None and previous[0] == previous[1] == start == end
            ):
                raise PatchError("Overlapping edits or duplicate insertion points are refused.")
            pieces.extend(source.lines[cursor:start])
            pieces.append(text)
            cursor = end
            previous = (start, end)
        pieces.extend(source.lines[cursor:])
        data = "".join(pieces).encode("utf-8")
        if data != source.data:
            changed[relative] = data
    if not changed:
        raise PatchError("Patch does not change any source bytes.")
    return changed


def _stage(parent, data, mode):
    name = ".kowalski-patch-" + uuid.uuid4().hex
    descriptor = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=parent)
    try:
        with os.fdopen(descriptor, "wb", closefd=False) as stream:
            stream.write(data)
            stream.flush()
            os.fchmod(descriptor, mode)
            os.fsync(descriptor)
        return name
    except BaseException:
        os.unlink(name, dir_fd=parent)
        raise
    finally:
        os.close(descriptor)


def _unchanged(bundle):
    for source in bundle.files:
        with _parent(bundle, source.path) as (parent, name):
            data, mode = _read(parent, name)
        if _sha(data) != source.sha256 or mode != source.mode:
            raise PatchError("A bundled source changed before patch application.")


def apply_response(snapshot: SourceBundle, content: str) -> dict:
    """Validate everything, stage replacements/backups, then commit or restore.

    Insertions at replacement boundaries are allowed; two insertions at the
    same boundary are ambiguous and refused. All edits refer to original lines.
    The adapter binds the response to this trusted request snapshot. Model
    output contains only path/start_line/end_line/text, never an echoed hash;
    the controller rechecks every bundled original SHA before and during commit.
    Native finish_reason/tool checks are the adapter's responsibility.
    """
    if not isinstance(snapshot, SourceBundle):
        raise PatchError("A trusted source bundle is required.")
    response = _json(content)
    changed = _prepare(snapshot, response)
    staged = []
    committed = []
    keep_backups = False
    try:
        _unchanged(snapshot)
        for source in snapshot.files:
            if source.path not in changed:
                continue
            with _parent(snapshot, source.path) as (parent, name):
                # Keep the parent descriptor pinned until cleanup/rollback.
                pinned = os.dup(parent)
                record = {"parent": pinned, "name": name, "source": source,
                          "replacement": None, "backup": None}
                staged.append(record)
                record["replacement"] = _stage(pinned, changed[source.path], source.mode)
                record["backup"] = _stage(pinned, source.data, source.mode)
        # No writes to target files occur until every edit and source is valid.
        _unchanged(snapshot)
        for record in staged:
            parent, name, source = record["parent"], record["name"], record["source"]
            with _parent(snapshot, source.path) as (visible_parent, _name):
                pinned_info, visible_info = os.fstat(parent), os.fstat(visible_parent)
                if (pinned_info.st_dev, pinned_info.st_ino) != (visible_info.st_dev, visible_info.st_ino):
                    raise PatchError("A source directory changed during patch commit.")
            data, mode = _read(parent, name)
            if _sha(data) != source.sha256 or mode != source.mode:
                raise PatchError("A source changed during patch commit.")
            os.replace(record["replacement"], name, src_dir_fd=parent, dst_dir_fd=parent)
            record["replacement"] = None
            committed.append(record)
            os.fsync(parent)
    except (OSError, PatchError) as exc:
        failures = []
        for record in reversed(committed):
            try:
                os.replace(record["backup"], record["name"], src_dir_fd=record["parent"],
                           dst_dir_fd=record["parent"])
                record["backup"] = None
                os.fsync(record["parent"])
            except OSError:
                failures.append(record["source"].path)
        if failures:
            keep_backups = True
            raise PatchError("Patch commit failed and rollback is incomplete; stop for recovery.",
                             rollback_failed=True) from exc
        if isinstance(exc, PatchError):
            raise
        raise PatchError(f"Patch commit failed; original files restored ({type(exc).__name__}, errno={exc.errno}).") from exc
    finally:
        cleanup_errors = []
        for record in staged:
            for key in ("replacement", "backup"):
                name = record[key]
                if name is not None and not (keep_backups and key == "backup"):
                    try:
                        os.unlink(name, dir_fd=record["parent"])
                    except OSError as exc:
                        if not isinstance(exc, FileNotFoundError):
                            cleanup_errors.append(exc)
            try:
                os.close(record["parent"])
            except OSError as exc:
                cleanup_errors.append(exc)
        if cleanup_errors:
            raise PatchError("Patch artifact cleanup failed; stop for recovery.",
                             rollback_failed=True) from cleanup_errors[0]
    return {"summary": response["summary"], "changed_paths": list(changed)}
