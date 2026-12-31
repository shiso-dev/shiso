"""Put a release together: the deploy archive, a list of contents for each processor type and
`release.json`, which names all of it. `scripts/sign_release.py sign` signs that file.

assemble.py VERSION --out DIR --image NAME=LAYOUT [--image ...] [--commit REV] [--repo DIR]
    --image   an image of SHISO's own: an OCI layout folder, as `docker buildx build` writes it with
              `--attest type=sbom`. One for each processor type. The compose file calls it
              ${NAME_IMAGE}, so `shiso` is ${SHISO_IMAGE}.
    --commit  what the archive, the compose file and the date are taken from; default HEAD
"""

import argparse
import gzip
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
PINNED = re.compile(r"[^@$]+@sha256:[0-9a-f]{64}")
VARIABLE = re.compile(r"\$\{(\w+)(?::\?[^}]*)?\}")
# What a server gets. No test, no key, no settings file.
ARCHIVE = (
    "deploy/prod",
    "deploy/dev/postgres-init",
    "docs",
    "LICENSE",
    "COPYING",
    "NOTICE",
    "THIRD_PARTY.md",
    ":(exclude)deploy/prod/Dockerfile",
    ":(exclude)docs/evidence",  # test locks and test output
    ":(exclude)docs/protocol/vectors",  # test vectors, with their keys
    ":(exclude,glob)**/.env*",
)
# What a list of contents must name, or its maker looked past a part of the image.
NAMED = {
    "shiso": (
        "pkg:pypi/django@",
        "pkg:npm/react@",
        "pkg:golang/(?!stdlib)",  # a module of the agent
        "pkg:deb/debian/",
    )
}

Downloads = list[tuple[str, str, int]]  # name, SHA-256, bytes


def git(repo: Path, *arguments: str) -> bytes:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "core.autocrlf=false", "-c", "tar.umask=022", *arguments],
        check=True,
        stdout=subprocess.PIPE,
    ).stdout


def blob(layout: Path, descriptor: dict[str, Any]) -> Any:
    kind, _, name = descriptor["digest"].partition(":")
    return json.loads((layout / "blobs" / kind / name).read_bytes())


def read_layout(layout: Path) -> dict[str, tuple[str, dict[str, Any] | None]]:
    """Processor type -> the image's digest and its list of contents."""
    images: dict[str, str] = {}
    lists: dict[str, dict[str, Any]] = {}  # the image's digest -> SPDX
    waiting = json.loads((layout / "index.json").read_bytes())["manifests"]
    while waiting:
        descriptor = waiting.pop(0)
        notes = descriptor.get("annotations", {})
        if "index" in descriptor["mediaType"]:
            waiting += blob(layout, descriptor)["manifests"]
        elif notes.get("vnd.docker.reference.type") == "attestation-manifest":
            for layer in blob(layout, descriptor)["layers"]:
                predicate = layer.get("annotations", {}).get("in-toto.io/predicate-type", "")
                if predicate.startswith("https://spdx.dev/"):
                    lists[notes["vnd.docker.reference.digest"]] = blob(layout, layer)["predicate"]
        else:
            platform = descriptor.get("platform") or blob(
                layout, blob(layout, descriptor)["config"]
            )
            images[f"{platform['os']}/{platform['architecture']}"] = descriptor["digest"]
    return {platform: (digest, lists.get(digest)) for platform, digest in images.items()}


def check_list(name: str, listed: dict[str, Any]) -> None:
    purls = [
        ref.get("referenceLocator", "").lower()
        for package in listed.get("packages", [])
        for ref in package.get("externalRefs", [])
    ]
    for wanted in NAMED.get(name, ()):
        if not any(re.match(wanted, purl) for purl in purls):
            kind = wanted.split("(")[0]
            sys.exit(f"assemble: the list of contents of {name} names no {kind}")


def other_images(compose: str, built: dict[str, Any]) -> list[str]:
    """Every image of the compose file is one of the built ones or is pinned by digest."""
    others: list[str] = []
    for service, said in yaml.safe_load(compose)["services"].items():
        image = str(said.get("image", ""))
        if variable := VARIABLE.fullmatch(image):
            if variable[1] not in built:
                sys.exit(f"assemble: {service} uses {variable[1]}, and no such image was given")
        elif not PINNED.fullmatch(image):
            sys.exit(f"assemble: {service}: the image {image!r} has no digest")
        elif image not in others:
            others.append(image)
    return others


def document(
    version: str,
    date: str,
    built: dict[str, dict[str, str]],
    others: list[str],
    downloads: Downloads,
) -> str:
    """One entry per line, for `sed` in check-release.sh and the installer. There is no key
    "files" in any spelling: with one, the agent could read this as its own manifest."""

    def block(name: str, lines: list[str], around: str) -> str:
        inside = ",\n".join(f"    {line}" for line in lines)
        return f'  "{name}": {around[0]}\n{inside}\n  {around[1]}'

    parts = [
        '  "kind": "shiso-release"',
        f'  "version": {json.dumps(version)}',
        f'  "date": {json.dumps(date)}',
        block("built_images", [f'"{k}": {json.dumps(v)}' for k, v in built.items()], "{}"),
        block("other_images", [json.dumps(image) for image in others], "[]"),
        block(
            "downloads",
            [json.dumps({"name": n, "sha256": s, "size": size}) for n, s, size in downloads],
            "[]",
        ),
    ]
    return "{\n" + ",\n".join(parts) + "\n}\n"


def assemble(repo: Path, commit: str, version: str, out: Path, images: list[str]) -> None:
    built: dict[str, dict[str, str]] = {}
    lists: dict[str, bytes] = {}
    for given in images:
        name, _, layout = given.partition("=")
        variable = f"{name.upper().replace('-', '_')}_IMAGE"
        for platform, (digest, listed) in read_layout(Path(layout)).items():
            if platform in built.setdefault(variable, {}):
                sys.exit(f"assemble: {name} for {platform} is given twice")
            if listed is None:
                sys.exit(f"assemble: {name} for {platform} has no list of contents")
            check_list(name, listed)
            built[variable][platform] = digest
            text = json.dumps(listed, indent=1, sort_keys=True) + "\n"
            lists[f"{name}-{version}-{platform.rsplit('/', 1)[1]}.spdx.json"] = text.encode()
    compose = git(repo, "show", f"{commit}:deploy/prod/compose.yaml").decode()
    others = other_images(compose, built)
    # `git archive` of a commit stamps the commit's time, and gzip is told to stamp none.
    archive = gzip.compress(git(repo, "archive", "--format=tar", commit, "--", *ARCHIVE), mtime=0)
    files = {f"shiso-{version}-deploy.tar.gz": archive, **dict(sorted(lists.items()))}
    out.mkdir(parents=True, exist_ok=True)
    downloads: Downloads = []
    for name, content in files.items():
        (out / name).write_bytes(content)
        downloads.append((name, hashlib.sha256(content).hexdigest(), len(content)))
    date = git(repo, "log", "-1", "--format=%cs", commit).decode().strip()
    text = document(version, date, built, others, downloads)
    (out / "release.json").write_bytes(text.encode())


def main() -> None:
    parser = argparse.ArgumentParser(description="Put a release together.")
    parser.add_argument("version")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--image", required=True, action="append")
    parser.add_argument("--commit", default="HEAD")
    parser.add_argument("--repo", type=Path, default=ROOT)
    args = parser.parse_args()
    assemble(args.repo, args.commit, args.version, args.out, args.image)


if __name__ == "__main__":
    main()
