import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

import checkout_eol as ce


SCRIPT = b"#!/bin/sh\necho test\n"


class ReleaseZip(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = Path(tmp.name) / "release.zip"

    def write(self, *entries):
        with zipfile.ZipFile(self.archive, "w") as out:
            for name, mode, data in entries:
                info = zipfile.ZipInfo(name)
                info.create_system = 3 if mode else 0
                info.external_attr = mode << 16
                out.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)

    def cli(self, code, *args):
        proc = subprocess.run([sys.executable, "-I", "-S", ce.__file__, "--zip",
                               self.archive, *args], capture_output=True)
        self.assertEqual(proc.returncode, code, proc.stderr)
        return proc.stdout

    def test_env(self):
        self.write(("go", 0o100755, b"#!/usr/bin/env node --private\n"))
        self.cli(0)
        data = self.cli(1, "--check-env", "--json")
        self.assertNotIn(b"private", data)
        self.assertEqual(json.loads(data)["findings"], [
            dict(path="go", rule="env-arguments", snapshot_env_args=True, worktree_env_args=None)])
        self.assertIn(b"env-arguments", self.cli(1, "--check-env"))

    def test_env_spacing(self):
        for line in [b"#! /bin/env\tbash\t-e", b"#!/usr/bin/env  A=b cmd\r\n",
                     b"#!/usr/bin/env -i node", b"#!/usr/bin/env python -u\n"]:
            self.assertTrue(ce.env_args(line))

    def test_env_ignore(self):
        for line in [b"#!/bin/sh -e", b"#!/usr/bin/env python  \t\r\n", b"#!/bin/environment x y",
                     b"#!/usr/bin/env -S node -r a", b"#!/bin/env -vS python -u",
                     b"#!/usr/bin/env --split-string=python -u", b"\n#!/usr/bin/env node -v"]:
            self.assertFalse(ce.env_args(line))

    def test_padding(self):
        self.write(("bin/go", 0o100755, b"  " + SCRIPT))
        self.cli(0)
        report = json.loads(self.cli(1, "--check-padding", "--json"))
        self.assertEqual(report["findings"], [dict(path="bin/go", rule="shebang-padding",
                                                   snapshot_padding=True, worktree_padding=None)])

    def test_padding_and_bom(self):
        self.write(("a", 0o100755, ce.BOM_UTF8 + b"\n\t" + SCRIPT))
        text = self.cli(1, "--check-padding", "--check-bom")
        self.assertIn(b"shebang-padding", text)
        self.assertIn(b"utf8-bom", text)

    def test_padding_ignores(self):
        self.write(("a", 0o100755, b" " + SCRIPT + b"\0"),
                   ("b", 0o100755, b"# comment\n" + SCRIPT),
                   ("c", 0o100755, SCRIPT))
        self.cli(0, "--check-padding")

    def test_wide_archive(self):
        for mark, encoding in ce.WIDE:
            body = mark + SCRIPT.decode().encode(encoding)
            self.write(("run", 0, body), ("other.bin", 0, mark + b"\0\0"),
                       ("pkg/.husky/commit-msg", 0, mark + "echo".encode(encoding)))
            self.cli(0)
            result = json.loads(self.cli(1, "--check-bom", "--json"))
            self.assertEqual(result["scripts"], 2)
            self.assertEqual([row["snapshot_encoding"] for row in result["findings"]],
                             [encoding, encoding])
            self.assertIn(b"wide-bom", self.cli(1, "--check-bom"))

    def test_launcher(self):
        self.write(("bin/start", 0o100644, SCRIPT.replace(b"\n", b"\r\n")))
        args = ["--require-exec", "bin/start"]
        rows = json.loads(self.cli(1, *args, "--json"))["findings"]
        self.assertEqual(rows, [dict(rule="exec-mode", mode="100644", path="bin/start"),
                                dict(rule="zip-crlf", first_line=True, path="bin/start")])
        self.assertIn(b"first_line=True", self.cli(1, *args))
        self.write(("bin/start", 0o100755, SCRIPT))
        self.cli(0, *args)

    def test_no_unix_mode(self):
        self.write(("run", 0, SCRIPT))
        result = self.cli(1, "--require-exec", "run", "--require-exec", "other", "--json")
        self.assertEqual(json.loads(result)["findings"], [
            dict(rule="exec-missing", path="other", mode=None),
            dict(rule="exec-mode", path="run", mode=None)])

    def test_special_and_large(self):
        self.write(("alias.sh", 0o120777, b"foo\r\n"), ("big", 0o100755, SCRIPT),
                   ("bin.sh", 0o100644, b"\0\r\n"))
        row = json.loads(self.cli(1, "--require-exec", "alias.sh", "--max-bytes", "10", "--json"))
        self.assertEqual((row["skipped_special"], row["skipped_large"], row["scripts"]), (1, 1, 0))
        self.assertEqual(row["findings"][0]["mode"], "120777")

    def test_bom_mixed(self):
        self.write(("start", 0o100755, ce.BOM_UTF8 + SCRIPT + b"exit\r\n"))
        self.cli(0)
        rows = json.loads(self.cli(1, "--check-bom", "--json"))["findings"]
        self.assertFalse(rows[0]["first_line"])
        self.assertEqual(rows[1]["rule"], "utf8-bom")

    def test_invalid(self):
        self.archive.write_bytes(b"bad")
        self.cli(2)
        for name in ("../start", "a//start", "/start", "C:/start"):
            self.write((name, 0o100755, SCRIPT))
            self.cli(2)
        # ZipInfo normalizes backslashes on Windows when writing.
        self.write(("a/start", 0o100755, SCRIPT))
        self.archive.write_bytes(self.archive.read_bytes().replace(b"a/start", b"a\\start"))
        self.cli(2)
        self.write(("bin/", 0o40755, b""), ("bin", 0o100755, SCRIPT))
        self.cli(2)

    def test_incompatible(self):
        self.write(("start.sh", 0o100755, SCRIPT))
        for args in (["HEAD"], ["--index"], ["-C", "."], ["--worktree"]):
            self.cli(2, *args)


class Checkout(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "sample 仓库"
        self.repo.mkdir()
        self.env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        self.env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_ATTR_NOSYSTEM="1")
        self.git("init", "--template=", "-b", "main")
        self.git("config", "core.autocrlf", "false")

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, capture_output=True, check=True,
                              env=self.env).stdout

    def commit(self, files):
        for name, data in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "commit", "-m", "snapshot")

    def audit(self, rev="HEAD", size=1048576):
        return ce.audit(self.repo, rev, size)

    def test_padding_worktree(self):
        self.commit({"run": SCRIPT, "other": b"\t" + SCRIPT, ".gitattributes": b"* -text\n"})
        (self.repo / "run").write_bytes(b"\n" + SCRIPT)
        (self.repo / "other").write_bytes(SCRIPT)
        report = ce.audit(self.repo, None, 1024, worktree=True, check_padding=True)
        self.assertEqual([(r["path"], r["snapshot_padding"], r["worktree_padding"])
                          for r in report["findings"]], [("other", True, False), ("run", False, True)])

    def test_padding_missing(self):
        self.commit({"go": b" " + SCRIPT, ".gitattributes": b"* -text\n"})
        (self.repo / "go").unlink()
        report = ce.audit(self.repo, None, 1024, worktree=True, check_padding=True)
        self.assertEqual({r["rule"] for r in report["findings"]},
                         {"shebang-padding", "worktree-unchecked"})

    def test_hook_and_text_batch(self):
        name = ".husky/pre-commit"
        body = b"\xff\xfe" + "echo hi".encode("utf-16-le")
        self.commit({name: body, "a.sh": SCRIPT, ".husky/notes": body,
                     ".gitattributes": b"* -text\n"})
        self.assertEqual(self.audit()["scripts"], 1)
        (self.repo / name).write_bytes(b"echo hi\n")
        (self.repo / "a.sh").write_bytes(body)
        report = ce.audit(self.repo, None, 1024, worktree=True, check_bom=True)
        self.assertEqual(report["scripts"], 2)
        self.assertEqual(report["findings"], [
            dict(path=name, rule="wide-bom", snapshot_encoding="utf-16-le", worktree_encoding=None),
            dict(path="a.sh", rule="wide-bom", snapshot_encoding=None, worktree_encoding="utf-16-le")])

    def test_required_entrypoint(self):
        name = "目录/start here"
        self.git("config", "core.filemode", "false")
        self.commit({name: SCRIPT, ".gitattributes": b"* text eol=lf\n"})
        self.git("update-index", "--chmod=+x", name)
        need = [name, name]
        self.assertEqual(ce.audit(self.repo, "HEAD", 1, require_exec=need)["findings"],
                         [dict(path=name, rule="exec-mode", mode="100644")])
        self.assertFalse(ce.audit(self.repo, None, 1, require_exec=need)["findings"])
        self.assertFalse(self.audit()["findings"])

    def test_exec_cli(self):
        self.commit({"entry": SCRIPT})
        args = [sys.executable, ce.__file__, "-C", str(self.repo), "--worktree",
                "--require-exec", "entry", "--require-exec", "Entry"]
        result = subprocess.run(args + ["--json"], capture_output=True)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual([r["rule"] for r in json.loads(result.stdout)["findings"]],
                         ["exec-missing", "exec-mode", "checkout-crlf"])
        result = subprocess.run(args, capture_output=True)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(b"100644", result.stdout)

    def test_exec_path(self):
        for path in ("", "/abs", "C:/run", "a//b", "../run", "./run", "a\\b"):
            with self.assertRaisesRegex(ValueError, "relative"):
                ce.audit(self.repo, "HEAD", 10, require_exec=[path])

    def test_checkout_agreement(self):
        files = dict.fromkeys(["entrypoint", "start.sh", "upper.SH", "目录/name with spaces",
                               "sub/run.sh", " noext", "sub/keep"], SCRIPT)
        self.commit({**files, ".gitattributes": b'*.sh text eol=lf\n" noext" text eol=lf\n',
                     "sub/.gitattributes": b"*.sh text eol=crlf\nkeep -text\n"})
        actual = self.repo.parent / "checkout"
        self.git("clone", "--no-checkout", "--no-local", ".", str(actual))
        self.git("-C", str(actual), "-c", "core.autocrlf=true", "-c", "core.ignoreCase=true",
                 "checkout", "-f", "HEAD")
        expected = sorted(p for p in files if b"\r\n" in (actual / p).read_bytes())
        self.assertIn("sub/run.sh", expected)
        self.assertNotIn("upper.SH", expected)
        self.assertNotIn(" noext", expected)
        report = self.audit()
        self.assertEqual(report["scripts"], len(files))
        self.assertEqual([r["path"] for r in report["findings"]], expected)

    def test_before_first_commit(self):
        (self.repo / "run").write_bytes(SCRIPT)
        self.git("add", "run")
        self.assertEqual(self.audit(None)["findings"][0]["path"], "run")

    def test_partially_staged(self):
        self.commit({"run": SCRIPT})
        attributes = self.repo / ".gitattributes"
        attributes.write_bytes(b"* text eol=lf\n")
        self.git("add", ".gitattributes")
        attributes.write_bytes(b"* text eol=crlf\n")
        index = self.repo / ".git/index"
        before = index.read_bytes()
        objects = self.repo / ".git/objects"
        old = set(objects.rglob("*"))
        report = self.audit(None)
        self.assertEqual(report["findings"], [])
        self.assertEqual(index.read_bytes(), before)
        self.assertEqual(set(objects.rglob("*")), old)
        self.assertEqual(report["tree"], self.git("write-tree").strip().decode())
        self.assertTrue(self.audit()["findings"])

    def test_split(self):
        self.commit({"run": SCRIPT})
        self.git("update-index", "--split-index")
        (self.repo / "second").write_bytes(SCRIPT)
        self.git("add", "second")
        report = self.audit(None)
        self.assertEqual(report["tree"], self.git("write-tree").strip().decode())
        self.assertEqual(report["scripts"], 2)

    def test_worktree(self):
        self.commit({"run": SCRIPT})
        linked = self.repo.parent / "linked"
        self.git("worktree", "add", "--detach", str(linked))
        self.git("-C", str(linked), "rm", "run")
        self.assertEqual(ce.audit(linked, None, 100)["scripts"], 0)
        self.assertEqual(self.audit(None)["scripts"], 1)

    def test_unmerged(self):
        self.commit({"run": SCRIPT})
        oid = self.git("rev-parse", "HEAD:run").strip()
        self.git("rm", "--cached", "run")
        subprocess.run(["git", "update-index", "--index-info"], cwd=self.repo,
                       env=self.env, input=b"100644 " + oid + b" 2\trun\n", check=True)
        with self.assertRaises(ValueError):
            self.audit(None)

    def test_current_after_attribute_change(self):
        self.commit({"run": SCRIPT, "sub/run.sh": SCRIPT})
        for path in ("run", "sub/run.sh"):
            (self.repo / path).write_bytes(SCRIPT.replace(b"\n", b"\r\n"))
        (self.repo / ".gitattributes").write_bytes(b"* text eol=lf\n")
        self.git("add", ".gitattributes")
        self.assertFalse(self.audit(None)["findings"])
        result = ce.audit(self.repo / "sub", None, 1024, True)
        self.assertEqual(result["findings"], [dict(path=p, rule="worktree-crlf", worktree="crlf")
                                               for p in ("run", "sub/run.sh")])

    def test_prediction_and_current(self):
        self.commit({"run": SCRIPT})
        for content, state in [(SCRIPT, "no-crlf"), (b"a\r\nb\n", "mixed"), (b"x\0", "binary")]:
            (self.repo / "run").write_bytes(content)
            row, = ce.audit(self.repo, None, 1024, True)["findings"]
            self.assertEqual((row["rule"], row["worktree"]), ("checkout-crlf", state))

    def test_unchecked(self):
        self.commit({"missing.sh": SCRIPT, "large.sh": SCRIPT, ".gitattributes": b"* -text\n"})
        (self.repo / "missing.sh").unlink()
        (self.repo / "large.sh").write_bytes(b"x" * 100)
        rows = ce.audit(self.repo, None, 50, True)["findings"]
        self.assertEqual([r["worktree"] for r in rows], ["large", "missing"])
        self.assertEqual([r["rule"] for r in rows], ["worktree-unchecked"] * 2)

    def test_indirect(self):
        target = self.repo.parent / "external"
        target.mkdir()
        link = self.repo / "folder"
        if os.name == "nt":
            subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(target)],
                           capture_output=True, check=True)
        else:
            link.symlink_to(target, target_is_directory=True)
        self.assertEqual(ce.current_state(self.repo, "folder/run", 100), ("link", None))

    def test_bom_shebang(self):
        self.commit({"boot": ce.BOM_UTF8 + SCRIPT, ".gitattributes": b"* text eol=lf\n"})
        self.assertEqual(self.audit()["scripts"], 0)
        report = ce.audit(self.repo, "HEAD", 100, check_bom=True)
        self.assertEqual(report["findings"], [
            dict(path="boot", rule="utf8-bom", snapshot_bom=True, worktree_bom=None)])

    def test_bom_changes(self):
        self.commit({"a.sh": ce.BOM_UTF8 + b"echo\n", "b": SCRIPT, ".gitattributes": b"* -text\n"})
        (self.repo / "a.sh").write_bytes(b"echo\n")
        (self.repo / "b").write_bytes(ce.BOM_UTF8 + SCRIPT)
        rows = ce.audit(self.repo, None, 100, True, True)["findings"]
        self.assertEqual([(r["snapshot_bom"], r["worktree_bom"]) for r in rows],
                         [(True, False), (False, True)])

    def test_both_reasons(self):
        self.commit({"x.sh": ce.BOM_UTF8 + SCRIPT, "notes": ce.BOM_UTF8 + b"data"})
        p = subprocess.run([sys.executable, "-I", ce.__file__, "-C", self.repo,
                            "--worktree", "--check-bom"], capture_output=True, env=self.env)
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn(b"checkout-crlf", p.stdout)
        self.assertIn(b"utf8-bom", p.stdout)
        self.assertNotIn(b"notes", p.stdout)

    def test_committed(self):
        self.commit({"run": b"#!/bin/sh\nexit 0\r\n"})
        self.assertEqual(self.audit()["findings"], [
            dict(path="run", rule="committed-crlf", first_line=False)])

    def test_bare(self):
        self.commit({"run": SCRIPT})
        dest = self.repo.parent / "bare.git"
        self.git("clone", "--bare", ".", str(dest))
        self.assertEqual(ce.audit(dest, "HEAD", 100), self.audit())

    def test_revision(self):
        self.commit({"run": SCRIPT})
        self.commit({".gitattributes": b"run text eol=lf\n"})
        self.assertTrue(self.audit("HEAD~1")["findings"][0]["first_line"])
        self.assertEqual(self.audit()["findings"], [])

    def test_local_overrides_ignored(self):
        self.commit({"run": SCRIPT})
        override = self.repo / ".git/info/attributes"
        override.parent.mkdir(exist_ok=True)
        override.write_bytes(b"* -text\n")
        (self.repo / ".gitattributes").write_bytes(b"* -text\n")
        self.git("add", ".gitattributes")
        before = (self.repo / ".git/index").read_bytes()
        self.assertEqual(self.audit()["findings"][0]["rule"], "checkout-crlf")
        self.assertEqual(before, (self.repo / ".git/index").read_bytes())

    def test_custom(self):
        self.commit({"bin": SCRIPT, "run.sh": SCRIPT, ".gitattributes":
                     b"bin filter=demo\nrun.sh working-tree-encoding=UTF-8\n"})
        self.git("config", "filter.demo.smudge", "exit 1")
        self.git("config", "filter.demo.required", "true")
        self.assertEqual([r["rule"] for r in self.audit()["findings"]], ["custom-transform"] * 2)

    def test_non_scripts(self):
        self.commit({"readme": b"text\n", "binary.sh": b"hello\0\n", "no-final": b"#!/bin/sh"})
        result = self.audit()
        self.assertEqual(result["scripts"], 1)
        self.assertFalse(result["findings"])

    def test_large(self):
        self.commit({"run": SCRIPT, "x.sh": b"pwd\n"})
        result = self.audit(size=4)
        self.assertEqual((result["skipped_large"], result["scripts"]), (1, 1))

    def test_batch(self):
        self.assertEqual([len(g) for g in ce.batches([(b"", b"", 1)] * 513)], [512, 1])

    def test_cli(self):
        self.commit({"a.sh": SCRIPT})
        for args, status in [(["--json"], 1), (["badrev"], 2), (["--max-bytes", "1"], 0),
                             (["--index", "--json"], 1), (["--index", "HEAD"], 2),
                             (["--worktree", "--json"], 1), (["--worktree", "HEAD"], 2)]:
            p = subprocess.run([sys.executable, "-I", ce.__file__, "-C", self.repo, *args],
                               capture_output=True, env=self.env)
            self.assertEqual(p.returncode, status, p.stderr)
            if status == 1:
                self.assertEqual(json.loads(p.stdout)["findings"][0]["path"], "a.sh")


if __name__ == "__main__":
    unittest.main()
