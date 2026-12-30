# Checkout EOL

Predict which scripts will contain CRLF after a Windows-style Git checkout,
even when every script in the commit uses LF. Run before sending a working
tree to Docker or copying scripts to a Unix host. A carriage return on a
shebang line can prevent startup. See the
[FreeSWITCH entrypoint report](https://github.com/signalwire/freeswitch/issues/2960).

## Run

Download and extract the source ZIP from Releases. Copy `checkout_eol.py`
anywhere. ZIP checks need only Python 3.9+. Repository checks also
need a recent Git on PATH with `--attr-source` and
`cat-file -Z` support. Tested on Windows with Git 2.54 and Python 3.9,
3.11, 3.12 and 3.14. No Python dependencies or hooks to install.

```sh
python checkout_eol.py -C path/to/repo
python checkout_eol.py -C path/to/bare.git --json HEAD
python checkout_eol.py -C path/to/repo --max-bytes 4194304 HEAD~1
```

Use a trusted, complete local repository. The default revision is HEAD.
No checkout is needed. The command reads the specified tree, including its
nested .gitattributes files. It does not change the source index, working
tree or Git configuration.

For example, with an extensionless LF script called `entrypoint` and no
attributes, output can look like this

```text
checkout-crlf 'entrypoint'
Scripts: 1 Skipped large: 0 Findings: 1
```

If the script should keep LF, add an explicit rule to the repository's
`.gitattributes` and commit it. Adapt the paths to your project.

```gitattributes
/entrypoint text eol=lf
*.sh text eol=lf
```

For CRLF already in the commit, review the script and its attributes,
then use `git add --renormalize -- entrypoint` on the intended file
and inspect the staged diff before committing. Rerun against the new
commit. An existing checkout may still have stale bytes.

## Check startup scripts in a release ZIP

A build can change both line endings and permissions after checkout.
See [FreeCol #108](https://github.com/FreeCol/freecol/issues/108).
Run this against the finished archive, including any directory prefix
in the exact, case-sensitive entry name.

```sh
python checkout_eol.py --zip release.zip --require-exec app/launch --check-bom --json
```

* `zip-crlf` identifies a script containing CRLF. If `first_line` is
  true, a Unix shebang can point to an interpreter ending in a carriage
  return. Rebuild with LF and check the artifact again.
* `exec-mode` means the requested entry lacks a recorded Unix owner
  execute bit or is not regular. A null mode means Unix mode information
  is unavailable. `exec-missing` means the path is absent. Check whether
  your packager stores permissions and your extractor honors them.
* Mode checks cover large files too. Content checks follow the usual
  script and size rules below. The ZIP is the snapshot for `utf8-bom`.
  ZIP reports omit the Git tree ID and add `skipped_special` for
  non-directory special entries such as symbolic links.

Use ordinary, trusted ZIPs with stored or deflated members. The tool
reads members without extracting them. It rejects duplicate paths,
backslashes and traversal components. The size limit is per file.
Total archive size, member count and decompression time are unbounded.
This does not validate safe extraction or simulate runtime permissions.
Use ZIP mode separately from Git options.

## Check staged changes before committing

```sh
git add .gitattributes entrypoint
python checkout_eol.py --index --json
```

Use `-C path/to/repo` if running elsewhere. This checks the entire staged
tree, including staged attribute rules, even before the first commit.
Unstaged edits and untracked scripts are ignored. Do not pass a revision
with `--index`. In JSON, `tree` identifies the snapshot created in the
temporary repository. It may not exist in the source object database.

Use a stable working tree with an existing, fully merged index. The tool
copies the worktree's default index and any split-index base before running
[git write-tree](https://git-scm.com/docs/git-write-tree) in temporary
storage. It ignores environment overrides including `GIT_INDEX_FILE`.
Do not rely on this mode for hooks using an alternate index. A linked
worktree has its own index. Select the intended worktree with `-C`.

## Check the directory being sent to Docker

Staging an LF rule does not necessarily rewrite existing scripts. Before
building from a local directory, compare its current files with a fresh
checkout of the staged tree.

```sh
python checkout_eol.py -C path/to/repo --worktree --json
```

This implies `--index`. Each line-ending finding includes `worktree`, the observed
state of that script on disk. For example, `checkout-crlf` with
`no-crlf` means the current file lacks CRLF but a fresh checkout would
introduce it. A `worktree-crlf` finding means only the current file
contains CRLF (`crlf` or `mixed`). Save local edits before refreshing
files or changing their line endings.

Missing files, links or Windows reparse points, nonregular paths,
NUL-containing files and oversized copies are reported as `missing`,
`link`, `not-regular`, `binary` or `large`. They produce a
`worktree-unchecked` finding if the prediction had no finding.
Only staged candidates are inspected. This does not discover untracked
scripts, compare other edits or evaluate .dockerignore. Use a stable
trusted worktree. To see Git's own index and working file classifications,
run `git ls-files --eol`.

## Check script and Husky hook encodings

Even a script with LF endings can fail if a byte order mark precedes
the shebang. See [ShellCheck SC1082](https://www.shellcheck.net/wiki/SC1082).

```sh
python checkout_eol.py --check-bom HEAD
python checkout_eol.py --check-bom --worktree --json
```

If a hook fails with [cannot execute binary file](https://github.com/typicode/husky/issues/1426#issuecomment-2188177328),
inspect its encoding before adjusting permissions. Windows PowerShell
redirection can produce UTF-16LE. With `--check-bom`, standard hook names
such as `.husky/pre-commit` and `.husky/commit-msg` are included even
without a shebang. This enables the ordinary line-ending checks too.

`wide-bom` flags UTF-16 and UTF-32 signatures in either byte order on
shell filenames, recognized hooks and files with a matching encoded
shebang. JSON fields `snapshot_encoding` and `worktree_encoding` identify
the signatures. Null means none detected or unavailable. Wide snapshots
skip checkout conversion and line-ending prediction. This checks the
prefix only. It cannot detect BOM-less UTF-16 reliably. Convert the
whole file to UTF-8 without BOM, use LF endings and stage the change.
Removing only the signature leaves the script incorrectly encoded.

This option also recognizes extensionless scripts starting with a UTF-8
BOM followed by `#!`. A separate `utf8-bom` finding can appear alongside
a CRLF finding. In JSON, `snapshot_bom` describes the commit or staged
blob. `worktree_bom` describes the current file and is null if unchecked
or unavailable. Save affected shell scripts as UTF-8 without BOM, stage
the changes and rerun the check.

## Check executable permissions for named entry points

A [container startup failure](https://github.com/LujiaJin/FlashVSR-Pro/issues/6)
can also come from missing execute permissions. To check the Git modes
of files you intend to run directly, use exact, case-sensitive paths
from the repository root with forward slashes.

```sh
python checkout_eol.py --require-exec docker/entrypoint.sh --require-exec bin/start HEAD
git update-index --chmod=+x -- docker/entrypoint.sh
python checkout_eol.py --index --require-exec docker/entrypoint.sh --json
```

The middle command stages the executable bit for a tracked file.
Review the staged change before committing. Each required path must be a
regular file with Git mode 100755. `exec-mode` includes the actual mode
(including symlinks or submodules). `exec-missing` means no leaf entry
exists at that path, including when the path is an ordinary directory.
Mode checks include binary and oversized entries. Script counts and CRLF
checks keep their usual scope. Even with `--worktree`, mode checks read
the index. Image build steps, mount options and runtime permissions can
change the result on a deployed system.

## Detect spaces or blank lines before a shebang

```sh
python checkout_eol.py -C path/to/repo --worktree --check-padding --json
python checkout_eol.py --zip release.zip --check-padding --check-bom
```

Direct launchers can fail when a script starts with spaces before
`#!`, even if running it via a shell works. See [ShellCheck SC1114](https://www.shellcheck.net/wiki/SC1114)
and [a desktop launcher report](https://github.com/patrickjaja/claude-desktop-extra/issues/17).
Move the shebang to byte zero in the script or its template and rebuild.

`--check-padding` includes extensionless text starting with one or more
spaces, tabs, CR or LF bytes before `#!`, optionally after a UTF-8 BOM.
A BOM alone requires --check-bom. This does not search past comments
or require every executable to have a shebang.

For `shebang-padding`, `snapshot_padding` describes the selected Git blob
or ZIP entry. `worktree_padding` describes the local copy, or is null if
unavailable or unchecked. Worktree checks only inspect files selected as
scripts in the index. Check generated, untracked launchers in a release ZIP.

## Check env arguments in the first line

Run `python checkout_eol.py --check-env --json` on a commit or add
--check-env to the index, worktree or ZIP checks. On systems passing
the words after the interpreter as one argument, a line like
`#!/usr/bin/env python3 -u` can ask env to find an executable literally
named "python3 -u". Where supported, use
`#!/usr/bin/env -S python3 -u` or move options into a wrapper.
See the [GNU env manual](https://www.gnu.org/software/coreutils/manual/html_node/env-invocation.html).

The env-arguments rule flags multiple space- or tab-separated words
after /usr/bin/env or /bin/env, except when the first word starts
with -S, -vS or --split-string=. JSON records snapshot_env_args and
worktree_env_args without printing arguments. Only first lines starting
directly with #! are examined. This heuristic assumes a single interpreter
argument. Unusual option combinations or filenames with spaces may
need manual review. It does not validate option syntax, kernel behavior
or availability of env features on the destination.

## Read the report

* `checkout-crlf` means Git introduced CRLF. `committed-crlf` means the
  original and checkout both contain CRLF. Either finding can include a
  mix of LF and CRLF. JSON includes `first_line` for these findings,
  true when the first line ends in CRLF.
* `custom-transform` means a filter or working-tree encoding was declared.
  Inspect these manually. The tool does not run custom filter drivers.
* Exit 0 means no findings in scope, 1 means review findings, 2 means
  usage, Git or input error. Git diagnostics can include local paths.
  JSON contains the tree ID, script count, skipped large file count
  and a sorted list of findings with relative paths and rule names.

## Model and limits

The scanner builds an empty temporary repository referencing local Git
objects. It uses [Git's own conversion](https://git-scm.com/docs/git-cat-file)
with `core.autocrlf=true`, `core.ignoreCase=true` and committed
[attributes](https://git-scm.com/docs/gitattributes). This lets it compare
identical blobs under different path rules. Local attribute overrides,
uncommitted edits, user settings and system filters are outside this
model. Use `git ls-files --eol` to inspect your current index and checkout.

By default, only regular files starting with `#!` or ending in .sh, .bash, .zsh or
.ksh are candidates. Executable mode is not required. Some scripts may
intentionally use CRLF. Except for wide signatures with `--check-bom`,
NUL-containing blobs are ignored. Symlinks and submodule
contents are ignored. Use UTF-8 paths. Files over 1 MiB are skipped by
default and counted before script detection. Raise `--max-bytes` if needed.
The scan reads all regular blobs within that limit in batches. It does
not execute scripts, build containers or check interpreter availability.

Run `python -m unittest -v` in the extracted source directory for the
tests, including a comparison against a real local Git checkout. MIT license.
