"""``aie dockerfile audit``: static review of Dockerfiles (user, pinning, secrets, layers, healthcheck)."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from ..common import Report, emit, read_text, resolve_input

SECRET_NAME = re.compile(r"(?i)(password|passwd|secret|token|api_?key|private_?key|access_?key)")


def instructions(text: str) -> list[tuple[int, str, str]]:
    """Return (line, INSTRUCTION, arguments) with continuations joined and comments dropped."""
    out, buf, start = [], "", 0
    for no, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not buf and (not stripped or stripped.startswith("#")):
            continue
        if buf and stripped.startswith("#"):
            continue
        if not buf:
            start = no
        if stripped.endswith("\\"):
            buf += stripped[:-1] + " "
            continue
        buf += stripped
        word, _, rest = buf.partition(" ")
        out.append((start, word.upper(), rest.strip()))
        buf = ""
    if buf:
        word, _, rest = buf.partition(" ")
        out.append((start, word.upper(), rest.strip()))
    return out


def audit(path: Path) -> Report:
    rep = Report("dockerfile audit", str(path))
    ins = instructions(read_text(path))
    if not ins:
        rep.add("empty", "high", "no instructions")
        return rep
    args: dict[str, str] = {}
    stages, last_user, healthcheck = 0, None, False
    for line, word, rest in ins:
        loc = f"line {line}"
        if word == "ARG":
            name, _, default = rest.partition("=")
            args[name.strip()] = default.strip().strip('"')
            if SECRET_NAME.search(name) and default:
                rep.add("secret-in-arg", "high", f"ARG {name.strip()} has a default value (kept in image history)", loc,
                        "use BuildKit secrets: RUN --mount=type=secret")
        elif word == "FROM":
            stages += 1
            last_user = None
            image = rest.split()[0]
            image = re.sub(r"\$\{?(\w+)\}?", lambda m: args.get(m.group(1), m.group(0)), image)
            tag = image.rsplit("/", 1)[-1]
            if image != "scratch" and "@sha256:" not in image and (":" not in tag or tag.endswith(":latest")):
                rep.add("unpinned-base", "medium", f"base image {image} is not pinned", loc)
        elif word == "USER":
            last_user = rest.split(":")[0]
        elif word == "HEALTHCHECK" and not rest.upper().startswith("NONE"):
            healthcheck = True
        elif word == "ADD":
            if re.search(r"https?://", rest):
                rep.add("add-url", "medium", "ADD downloads a URL without checksum verification", loc,
                        "use curl with a pinned checksum in RUN, or ADD --checksum")
            elif not re.search(r"\.(tar|tgz|tar\.gz|tar\.xz|tar\.bz2)\b", rest):
                rep.add("add-instead-of-copy", "low", "ADD used for plain files; prefer COPY", loc)
        elif word == "ENV":
            for m in re.finditer(r"(\w+)=(\"[^\"]*\"|\S+)", rest):
                if SECRET_NAME.search(m.group(1)) and m.group(2) not in ('""', "''"):
                    rep.add("secret-in-env", "high", f"ENV {m.group(1)} set in the image", loc)
        elif word == "RUN":
            if re.search(r"(curl|wget)[^|;&]*\|\s*(sudo\s+)?(ba|z|da)?sh\b", rest):
                rep.add("pipe-to-shell", "high", "remote script piped into a shell", loc)
            if "apt-get install" in rest:
                if "--no-install-recommends" not in rest:
                    rep.add("apt-recommends", "low", "apt-get install without --no-install-recommends", loc)
                if "rm -rf /var/lib/apt/lists" not in rest:
                    rep.add("apt-cache", "low", "apt lists not removed in the same layer", loc)
            if re.search(r"\bsudo\b", rest):
                rep.add("sudo", "medium", "sudo inside a build", loc)
            if re.search(r"chmod\s+(-R\s+)?777", rest):
                rep.add("chmod-777", "medium", "world-writable permissions", loc)
        elif word == "EXPOSE" and re.search(r"\b22\b", rest):
            rep.add("ssh-port", "medium", "SSH port exposed", loc)
        elif word == "COPY" and re.match(r"^(--\S+\s+)*\.\s+\S+", rest):
            if not (path.parent / ".dockerignore").exists():
                rep.add("copy-all-no-dockerignore", "medium", "COPY . without a .dockerignore (secrets, .git, .env)", loc)
    if last_user in (None, "root", "0"):
        rep.add("runs-as-root", "high", "final stage runs as root (no USER or USER root)",
                hint="create a system user and switch with USER")
    if not healthcheck:
        rep.add("no-healthcheck", "low", "no HEALTHCHECK (define it here or in compose)")
    rep.data["stages"] = stages
    if stages > 1:
        rep.notes.append(f"multi-stage build with {stages} stages")
    return rep


def register(sub: argparse._SubParsersAction) -> None:
    from ..cli import add_output_args

    p = sub.add_parser("dockerfile", help="Dockerfile analysis")
    dsub = p.add_subparsers(dest="dockerfile_cmd", required=True)
    q = dsub.add_parser("audit", help="static audit of Dockerfiles")
    q.add_argument("files", nargs="+")
    add_output_args(q)
    q.set_defaults(func=cmd_audit)


def cmd_audit(a: argparse.Namespace) -> int:
    failed = False
    for f in a.files:
        rep = audit(resolve_input(f))
        emit(rep.render(a.format))
        failed = failed or rep.failed(a.fail_on)
    return 1 if failed else 0
