"""Predict CRLF in scripts after Git checkout with core.autocrlf=true."""
import argparse
from codecs import BOM_UTF8
import json
import os
from pathlib import Path, PureWindowsPath
import shutil
import stat
import subprocess
import sys
import tempfile


def git(repo, env, *args, data=None):
    result = subprocess.run(["git", *args], env=env, cwd=repo, input=data,
                            capture_output=True)
    if result.returncode or result.stderr:
        raise ValueError(result.stderr.decode("utf-8", "replace") or "Git failed")
    return result.stdout


def batches(entries):
    group = []
    total = 0
    for entry in entries:
        group.append(entry)
        total += entry[2]
        if total >= 4 * 1024 * 1024 or len(group) == 512:
            yield group
            group, total = [], 0
    if group:
        yield group


def candidates(run, group, check_bom):
    raw = run("cat-file", "--batch", "-Z", data=b"".join(oid + b"\0" for oid, _, _ in group))
    pos = 0
    scripts = []
    for oid, path, size in group:
        header = oid + b" blob " + str(size).encode() + b"\0"
        if not raw.startswith(header, pos):
            raise ValueError("Unexpected Git blob header")
        pos += len(header)
        body = raw[pos:pos + size]
        pos += size + 1
        if b"\0" in body:
            continue
        shebang = body.startswith(b"#!") or (check_bom and body.startswith(BOM_UTF8 + b"#!"))
        if shebang or path.lower().endswith((b".sh", b".bash", b".zsh", b".ksh")):
            scripts.append((oid, path, body))
    if pos != len(raw):
        raise ValueError("Unexpected Git batch length")
    return scripts


def finding(path, body, checkout):
    if b"\r\n" in checkout:
        rule = "committed-crlf" if b"\r\n" in body else "checkout-crlf"
        yield dict(path=path.decode(), rule=rule,
                   first_line=checkout.split(b"\n", 1)[0].endswith(b"\r"))


def inspect_scripts(run, scripts):
    attrs = run("check-attr", "-z", "--stdin", "filter", "working-tree-encoding",
                data=b"".join(path + b"\0" for _, path, _ in scripts)).split(b"\0")
    if len(attrs) != 6 * len(scripts) + 1:
        raise ValueError("Unexpected Git attribute response")
    supported = []
    for index, (oid, path, body) in enumerate(scripts):
        values = attrs[6 * index:6 * index + 6]
        if values[0] != path or values[3] != path:
            raise ValueError("Git attribute path mismatch")
        if any(v not in (b"unspecified", b"unset") for v in values[2::3]):
            yield dict(path=path.decode(), rule="custom-transform")
        elif path[:1].isspace():
            # Batch parsing consumes leading whitespace from the attribute path.
            checkout = run("cat-file", "--filters", "--path=" + path.decode(), oid.decode())
            yield from finding(path, body, checkout)
        else:
            supported.append((oid, path, body))
    if not supported:
        return
    # Git's batch header describes the original size, even after conversion.
    output = run("cat-file", "--filters", "--batch", "-Z",
                 data=b"".join(oid + b" " + path + b"\0" for oid, path, _ in supported))
    fields = output.split(b"\0")
    if len(fields) != 2 * len(supported) + 1 or fields[-1]:
        raise ValueError("Unexpected filtered batch framing")
    for index, (oid, path, body) in enumerate(supported):
        header, checkout = fields[index * 2:index * 2 + 2]
        if not header.startswith(oid + b" blob "):
            raise ValueError("Unexpected filtered blob header")
        yield from finding(path, body, checkout)


def staged_tree(repo, env, tmp):
    if git(repo, env, "rev-parse", "--is-inside-work-tree").strip() != b"true":
        raise ValueError("--index requires a working tree")
    target = Path(tmp) / ".git"
    index = git(repo, env, "rev-parse", "--path-format=absolute", "--git-path", "index")
    shutil.copyfile(index.rstrip(b"\r\n").decode(), target / "index")
    shared = git(repo, env, "rev-parse", "--path-format=absolute", "--shared-index-path")
    if shared.strip():
        path = Path(shared.rstrip(b"\r\n").decode())
        if not path.name.startswith("sharedindex."):
            raise ValueError("Unexpected shared index path")
        shutil.copyfile(path, target / path.name)
    return git(tmp, env, "write-tree").strip().decode()


def current_state(root, name, limit):
    path = Path(name)
    if path.anchor or ".." in path.parts or (os.name == "nt" and (":" in name or "\\" in name)):
        raise ValueError("Unsupported script path")
    current = root
    try:
        for part in path.parts:
            current = current / part
            info = current.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024:
                return "link", None
        if not stat.S_ISREG(info.st_mode):
            return "not-regular", None
        if info.st_size > limit:
            return "large", None
        with current.open("rb") as stream:
            data = stream.read(limit + 1)
    except (FileNotFoundError, NotADirectoryError):
        return "missing", None
    if len(data) > limit:
        return "large", None
    if b"\0" in data:
        return "binary", None
    bom = data.startswith(BOM_UTF8)
    if b"\r\n" in data:
        return ("mixed" if b"\n" in data.replace(b"\r\n", b"") else "crlf"), bom
    return "no-crlf", bom


def audit(repo, rev, max_bytes, worktree=False, check_bom=False, require_exec=()):
    required = {}
    for name in require_exec:
        if (PureWindowsPath(name).drive or "\\" in name
                or any(part in ("", ".", "..") for part in name.split("/"))):
            raise ValueError("Expected a repository-relative path using forward slashes")
        required[name.encode()] = name
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
               GIT_ATTR_NOSYSTEM="1", GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1",
               GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0")
    fmt = git(repo, env, "rev-parse", "--show-object-format").strip().decode()
    objects = git(repo, env, "rev-parse", "--path-format=absolute", "--git-path", "objects")
    with tempfile.TemporaryDirectory() as tmp:
        git(tmp, env, "init", "-q", "--template=", "--object-format=" + fmt, "-b", "main")
        alternates = Path(tmp) / ".git/objects/info/alternates"
        objects = objects.rstrip(b"\r\n")
        if b"\n" in objects or b"\r" in objects:
            raise ValueError("Unsupported object directory")
        alternates.write_bytes(objects + b"\n")
        if rev is None:
            tree = staged_tree(repo, env, tmp)
        else:
            tree = git(repo, env, "rev-parse", "--verify", "--end-of-options",
                       rev + "^{tree}").strip().decode()
        report = dict(tree=tree, scripts=0, skipped_large=0, findings=[])
        if worktree:
            top = git(repo, env, "rev-parse", "--show-toplevel").rstrip(b"\r\n")
            root = Path(top.decode()).resolve(strict=True)

        def run(*args, data=None):
            return git(tmp, env, "-c", "core.autocrlf=true", "-c", "core.ignoreCase=true",
                       "-c", "core.attributesFile=" + os.devnull, "--attr-source=" + tree,
                       *args, data=data)

        def entries():
            for row in run("ls-tree", "-rlz", tree).split(b"\0"):
                if not row:
                    continue
                meta, path = row.split(b"\t", 1)
                mode, _, oid, size = meta.split()
                if path in required:
                    name = required.pop(path)
                    if mode != b"100755":
                        report["findings"].append(dict(path=name, rule="exec-mode",
                                                       mode=mode.decode("ascii")))
                if mode not in (b"100644", b"100755"):
                    continue
                if int(size) > max_bytes:
                    report["skipped_large"] += 1
                    continue
                yield oid, path, int(size)

        for group in batches(entries()):
            scripts = candidates(run, group, check_bom)
            report["scripts"] += len(scripts)
            if scripts:
                results = list(inspect_scripts(run, scripts))
                if worktree or check_bom:
                    indexed = {row["path"]: row for row in results}
                    for _, raw, body in scripts:
                        name = raw.decode()
                        state, bom = current_state(root, name, max_bytes) if worktree else (None, None)
                        if check_bom and (bom or body.startswith(BOM_UTF8)):
                            results.append(dict(path=name, rule="utf8-bom",
                                                snapshot_bom=body.startswith(BOM_UTF8),
                                                worktree_bom=bom))
                        if not worktree:
                            continue
                        if name in indexed:
                            indexed[name]["worktree"] = state
                        elif state != "no-crlf":
                            rule = "worktree-crlf" if state in ("mixed", "crlf") else "worktree-unchecked"
                            results.append(dict(path=name, rule=rule, worktree=state))
                report["findings"].extend(results)
        for name in required.values():
            report["findings"].append(dict(path=name, rule="exec-missing", mode=None))
    report["findings"].sort(key=lambda item: item["path"])
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-C", default=".", dest="repo")
    parser.add_argument("rev", nargs="?")
    parser.add_argument("--index", action="store_true", help="inspect the staged snapshot")
    parser.add_argument("--worktree", action="store_true",
                        help="also inspect current copies of staged scripts (implies --index)")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--require-exec", action="append", default=[], metavar="PATH",
                        help="require Git mode 100755 at an exact repository path (repeatable)")
    parser.add_argument("--check-bom", action="store_true", help="also flag leading UTF-8 byte order marks")
    parser.add_argument("--max-bytes", type=int, default=1048576)
    args = parser.parse_args()
    if args.worktree:
        args.index = True
    if args.index and args.rev is not None:
        parser.error("choose --index or a revision")
    if args.max_bytes <= 0:
        parser.error("--max-bytes must be positive")
    try:
        result = audit(args.repo, None if args.index else args.rev or "HEAD",
                       args.max_bytes, args.worktree, args.check_bom, args.require_exec)
    except (OSError, ValueError) as error:
        print(ascii(str(error)), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        for item in result["findings"]:
            if item["rule"] in ("exec-mode", "exec-missing"):
                print(item["rule"], ascii(item["path"]), "mode:", item["mode"])
                continue
            if item["rule"] == "utf8-bom":
                print("utf8-bom", ascii(item["path"]), "snapshot:", item["snapshot_bom"],
                      "worktree:", item["worktree_bom"])
                continue
            detail = ["worktree=" + item["worktree"]] if args.worktree else []
            print(item["rule"], ascii(item["path"]), *detail)
        print("Scripts:", result["scripts"], "Skipped large:", result["skipped_large"],
              "Findings:", len(result["findings"]))
    return int(bool(result["findings"]))


if __name__ == "__main__":
    sys.exit(main())
