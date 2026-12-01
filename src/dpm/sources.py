"""File access shared by local validation and immutable Git snapshots."""

from __future__ import annotations

import os
import stat
import subprocess
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath

from dpm.lib.inputs import InputError, parse_json, parse_manifest, parse_yaml


def _git(directory: Path, *arguments: str, input_data: bytes | None = None) -> bytes:
    try:
        environment = os.environ.copy()
        # An explicit repo_path must not silently become another repository or
        # a filtered namespace through the caller's shell environment. Preserve
        # object directories: server-side quarantine supplies objects that way.
        for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
                    "GIT_NAMESPACE", "GIT_PREFIX"):
            environment.pop(key, None)
        environment["GIT_NO_LAZY_FETCH"] = "1"
        return subprocess.run(
            ["git", "--no-replace-objects", "-C", str(directory), *arguments],
            input=input_data, capture_output=True, check=True, env=environment,
        ).stdout
    except subprocess.CalledProcessError as error:
        reason = error.stderr.decode("utf-8", errors="replace").strip()
        raise InputError(" ".join(arguments), "git", reason or str(error)) from error
    except (OSError, ValueError) as error:
        raise InputError(directory, "git", str(error)) from error


def _decode(value: bytes, source: str) -> str:
    try:
        return value.decode("utf-8")
    except UnicodeError as error:
        raise InputError(source, "decode", str(error)) from error


class Source(ABC):
    """A single input source. Git reads never consult the working tree."""

    identity: str

    @abstractmethod
    def path(self, path: str | Path) -> Path: ...

    @abstractmethod
    def kind(self, path: str | Path) -> str: ...

    @abstractmethod
    def read_bytes(self, path: str | Path) -> bytes: ...

    @abstractmethod
    def find_manifests(self, root: str | Path) -> list[Path]: ...

    @abstractmethod
    def cache_key(self, path: str | Path) -> tuple: ...

    def label(self, path: str | Path) -> str:
        return f"{self.identity}:{self.path(path).as_posix()}"

    def text(self, path: str | Path) -> str:
        return _decode(self.read_bytes(path), self.label(path))

    def manifest(self, path: str | Path) -> dict:
        return parse_manifest(self.text(path), self.label(path))

    def json(self, path: str | Path) -> dict:
        return parse_json(self.text(path), self.label(path))

    def yaml(self, path: str | Path) -> dict:
        return parse_yaml(self.text(path), self.label(path))

    def require(self, path: str | Path, kind: str) -> Path:
        path = self.path(path)
        actual = self.kind(path)
        if actual != kind:
            stage = "read" if actual == "missing" else "resolve_resource"
            raise InputError(self.label(path), stage, f"expected {kind}; found {actual}")
        return path

    def resource(self, manifest: str | Path, reference: str) -> Path:
        """Resolve a declared resource within this contract's directory.

        Check each traversed component before normalising '..', so a symlink
        cannot be hidden by a subsequent parent component.
        """
        root = self.path(manifest).parent
        if (not isinstance(reference, str) or not reference or "\\" in reference
                or PurePosixPath(reference).is_absolute() or PureWindowsPath(reference).drive
                or ":" in reference or "\0" in reference):
            raise InputError(self.label(manifest), "resolve_resource", f"unsupported resource path {reference!r}")
        self.require(root, "directory")
        current = root
        parts = reference.split("/")
        for index, part in enumerate(parts):
            if not part or part == ".":
                continue
            if part == "..":
                if current == root:
                    raise InputError(self.label(manifest), "resolve_resource", f"resource escapes contract directory: {reference}")
                self.require(current, "directory")
                current = current.parent
                continue
            self.require(current, "directory")
            current = current / part
            if index != len(parts) - 1:
                self.require(current, "directory")
        return self.require(current, "file")


@dataclass(frozen=True)
class TreeEntry:
    mode: str
    object_type: str
    oid: str

    @property
    def kind(self) -> str:
        if self.mode == "120000":
            return "symlink"
        if self.mode == "160000" or self.object_type == "commit":
            return "submodule"
        if self.object_type == "tree":
            return "directory"
        if self.object_type == "blob" and self.mode in ("100644", "100755"):
            return "file"
        return "unsupported object"


class GitSource(Source):
    """A commit pinned once; tree modes and blob OIDs come from that commit."""

    def __init__(self, repo_path: str | Path, ref: str) -> None:
        directory = Path(repo_path).absolute()
        bare = _git(directory, "rev-parse", "--is-bare-repository").strip() == b"true"
        root_option = "--absolute-git-dir" if bare else "--show-toplevel"
        self.repo_path = Path(_decode(_git(directory, "rev-parse", root_option), str(directory)).rstrip("\n"))
        self.commit = _decode(_git(self.repo_path, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"), ref).strip()
        self.identity = f"git:{self.repo_path}@{self.commit}"
        self._entries: dict[Path, TreeEntry] = {}
        self._blobs: dict[str, bytes] = {}
        tree = _git(self.repo_path, "ls-tree", "-r", "-t", "-z", "--full-tree", self.commit)
        for record in tree.split(b"\0"):
            if not record:
                continue
            header, separator, name = record.partition(b"\t")
            fields = header.split()
            if not separator or len(fields) != 3:
                raise InputError(self.identity, "git", "malformed ls-tree entry")
            mode, object_type, oid = (part.decode("ascii") for part in fields)
            path = Path(_decode(name, self.identity))
            self._entries[path] = TreeEntry(mode, object_type, oid)

    def path(self, path: str | Path) -> Path:
        value = Path(path)
        if value.is_absolute():
            try:
                value = value.relative_to(self.repo_path)
            except ValueError as error:
                raise InputError(path, "resolve_resource", "path is outside Git repository") from error
        parts: list[str] = []
        for part in value.parts:
            if part == "..":
                if not parts:
                    raise InputError(path, "resolve_resource", "path escapes Git repository")
                entry = self._entries.get(Path(*parts))
                if entry is None or entry.kind != "directory":
                    raise InputError(path, "resolve_resource", "parent traversal crosses a missing or unsupported directory")
                parts.pop()
            elif part != ".":
                parts.append(part)
        return Path(*parts)

    def kind(self, path: str | Path) -> str:
        path = self.path(path)
        if path == Path("."):
            return "directory"
        for ancestor in reversed(path.parents):
            entry = self._entries.get(ancestor)
            if entry and entry.kind != "directory":
                return entry.kind
        entry = self._entries.get(path)
        return entry.kind if entry else "missing"

    def read_bytes(self, path: str | Path) -> bytes:
        path = self.require(path, "file")
        oid = self._entries[path].oid
        if oid not in self._blobs:
            try:
                self._blobs[oid] = _git(self.repo_path, "cat-file", "blob", oid)
            except InputError as error:
                raise InputError(self.label(path), error.stage, error.cause) from error
        return self._blobs[oid]

    def tree_oid(self, root: str | Path) -> str:
        root = self.require(root, "directory")
        if root == Path("."):
            return _decode(_git(self.repo_path, "rev-parse", f"{self.commit}^{{tree}}"), self.identity).strip()
        return self._entries[root].oid

    def find_manifests(self, root: str | Path) -> list[Path]:
        root = self.require(root, "directory")
        paths = [p for p in self._entries if p.name == "manifest.yaml" and p.is_relative_to(root)]
        # A linked directory could hide contracts. Reject it rather than silently
        # treating an uninspectable subtree as an empty catalogue.
        for path, entry in self._entries.items():
            if path.is_relative_to(root) and entry.kind in ("symlink", "submodule"):
                raise InputError(self.label(path), "discover", f"unsupported {entry.kind} under catalogue root")
        return sorted(self.require(path, "file") for path in paths)

    def cache_key(self, path: str | Path) -> tuple:
        path = self.require(path, "file")
        return self.identity, path, self._entries[path].oid

    def changed_paths(self, other: GitSource) -> list[str]:
        paths = self._entries.keys() | other._entries.keys()
        return sorted(path.as_posix() for path in paths
                      if self._entries.get(path) != other._entries.get(path)
                      and any(entry is not None and entry.kind != "directory"
                              for entry in [self._entries.get(path), other._entries.get(path)]))


class LocalSource(Source):
    """Explicit working-copy input, with the same contract resource boundary."""

    def __init__(self, directory: str | Path = ".") -> None:
        self.directory = self._normalise(Path.cwd() / directory)
        self.identity = f"worktree:{self.directory}"

    def path(self, path: str | Path) -> Path:
        return self._normalise(self.directory / path)

    @staticmethod
    def _normalise(path: Path) -> Path:
        """Check traversed directories before removing parent components.

        lstat on only the final component would still follow links in ancestors.
        Do not use resolve/abspath: both can hide the path the caller supplied.
        """
        current = Path(path.anchor)
        for part in path.parts[1:]:
            actual = LocalSource._kind_at(current)
            if actual != "directory":
                stage = "read" if actual == "missing" else "resolve_resource"
                raise InputError(path, stage, f"path traversal needs a directory; found {actual} at {current}")
            current = current.parent if part == ".." else current / part
        return current

    def kind(self, path: str | Path) -> str:
        return self._kind_at(self.path(path))

    @staticmethod
    def _kind_at(path: Path) -> str:
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            return "missing"
        except OSError as error:
            raise InputError(path, "read", str(error)) from error
        if stat.S_ISLNK(mode):
            return "symlink"
        if stat.S_ISDIR(mode):
            return "directory"
        if stat.S_ISREG(mode):
            return "file"
        return "unsupported object"

    def read_bytes(self, path: str | Path) -> bytes:
        path = self.require(path, "file")
        try:
            return path.read_bytes()
        except (OSError, ValueError) as error:
            raise InputError(path, "read", str(error)) from error

    def find_manifests(self, root: str | Path) -> list[Path]:
        root = self.require(root, "directory")
        result: list[Path] = []

        def walk(directory: Path) -> None:
            try:
                children = sorted(directory.iterdir())
            except OSError as error:
                raise InputError(directory, "discover", str(error)) from error
            for child in children:
                if child.name == ".git":
                    continue
                kind = self.kind(child)
                if kind == "symlink":
                    raise InputError(child, "discover", "symlinks under catalogue root are unsupported")
                if kind == "directory":
                    walk(child)
                elif child.name == "manifest.yaml":
                    result.append(self.require(child, "file"))

        walk(root)
        return result

    def cache_key(self, path: str | Path) -> tuple:
        path = self.require(path, "file")
        try:
            info = path.stat()
        except OSError as error:
            raise InputError(path, "read", str(error)) from error
        return self.identity, path, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
