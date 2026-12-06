#!/usr/bin/env python3
"""Generate and validate a CycloneDX 1.5 JSON SBOM for Open Suite releases."""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import platform
import re
import sys
import uuid
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UUID_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://github.com/scottsturrock/open-suite")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
ISO_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
SEMVER_NAME_RE = re.compile(r"^(.+)-(\d+(?:\.[0-9A-Za-z._-]+)*)\.jar$")


def parse_versions(path: Path) -> dict[str, str]:
    versions: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        versions[k.strip()] = v.strip().strip('"').strip("'")
    return versions


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def timestamp_iso(version: str) -> str:
    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})", version)
    if m:
        y, mo, d, hh, mm, ss = m.groups()
        return f"{y}-{mo}-{d}T{hh}:{mm}:{ss}Z"
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_zap_addon_meta(zap_path: Path) -> tuple[dict[str, str], list[str]]:
    with zipfile.ZipFile(zap_path, "r") as zf:
        names = zf.namelist()
        xml_bytes = zf.read("ZapAddOn.xml")
    root = ET.fromstring(xml_bytes)
    meta = {
        "name": (root.findtext("name") or "").strip(),
        "version": (root.findtext("version") or "").strip(),
        "status": (root.findtext("status") or "").strip(),
        "author": (root.findtext("author") or "").strip(),
        "url": (root.findtext("url") or "").strip(),
        "xml": xml_bytes.decode("utf-8", "replace"),
    }
    return meta, names


def parse_jar_name_version(filename: str) -> tuple[str, str]:
    m = SEMVER_NAME_RE.match(filename)
    if m:
        return m.group(1), m.group(2)
    return filename.removesuffix(".jar"), "unknown"


def make_component(
    bom_ref: str,
    comp_type: str,
    name: str,
    version: str,
    sha256: str,
    *,
    purl: str | None = None,
    license_id: str | None = None,
    supplier: str | None = None,
    properties: list[dict[str, str]] | None = None,
) -> dict:
    comp: dict = {
        "bom-ref": bom_ref,
        "type": comp_type,
        "name": name,
        "version": version,
        "hashes": [{"alg": "SHA-256", "content": sha256.lower()}],
    }
    if purl:
        comp["purl"] = purl
    if license_id:
        comp["licenses"] = [{"license": {"id": license_id}}]
    if supplier:
        comp["supplier"] = {"name": supplier}
    if properties:
        comp["properties"] = properties
    return comp


def build_sbom(
    version: str,
    commit: str,
    lib_dir: Path,
    engine_dir: Path | None,
    allow_missing_engine: bool,
) -> dict:
    versions = parse_versions(ROOT / "tools" / "versions")
    components: list[dict] = []
    root_deps: list[str] = []
    zap_deps: list[str] = []

    # 1. Vendored Maven Central jars verified against tools/versions (no unpinned extras).
    bc_ver = versions["BOUNCYCASTLE_VERSION"]
    brotli_ver = versions["BROTLI_DEC_VERSION"]
    expected_libs = [
        ("bcprov-jdk18on", f"bcprov-jdk18on-{bc_ver}.jar", bc_ver, versions["BOUNCYCASTLE_PROV_SHA256"], "org.bouncycastle", "MIT"),
        ("bcpkix-jdk18on", f"bcpkix-jdk18on-{bc_ver}.jar", bc_ver, versions["BOUNCYCASTLE_PKIX_SHA256"], "org.bouncycastle", "MIT"),
        ("bcutil-jdk18on", f"bcutil-jdk18on-{bc_ver}.jar", bc_ver, versions["BOUNCYCASTLE_UTIL_SHA256"], "org.bouncycastle", "MIT"),
        ("dec", f"dec-{brotli_ver}.jar", brotli_ver, versions["BROTLI_DEC_SHA256"], "org.brotli", "MIT"),
    ]
    actual_lib_jars = {p.name for p in lib_dir.glob("*.jar")}
    expected_lib_names = {item[1] for item in expected_libs}
    unexpected_libs = sorted(actual_lib_jars - expected_lib_names)
    if unexpected_libs:
        raise ValueError(f"Unpinned jars present in {lib_dir}: {unexpected_libs}")

    for artifact, filename, ver, expected_sha, group, lic in expected_libs:
        jar_path = lib_dir / filename
        if not jar_path.is_file():
            raise FileNotFoundError(f"Missing vendored library: {jar_path}")
        actual_sha = sha256_file(jar_path)
        if actual_sha != expected_sha.lower():
            raise ValueError(f"Hash mismatch for {jar_path}: expected {expected_sha}, got {actual_sha}")
        ref = f"lib:{artifact}@{ver}"
        components.append(
            make_component(
                ref,
                "library",
                f"{group}:{artifact}",
                ver,
                actual_sha,
                purl=f"pkg:maven/{group}/{artifact}@{ver}",
                license_id=lic,
            )
        )
        root_deps.append(ref)

    # 2. OWASP ZAP engine, transitive engine jars, and plugins when present.
    if engine_dir is not None and engine_dir.is_dir():
        zap_ver = versions["ZAP_VERSION"]
        zap_jars = sorted(engine_dir.glob("zap-*.jar"))
        expected_zap_jar = engine_dir / f"zap-{zap_ver}.jar"
        if not zap_jars or zap_jars != [expected_zap_jar]:
            raise FileNotFoundError(f"Expected single {expected_zap_jar.name} in {engine_dir}, found {[p.name for p in zap_jars]}")
        zap_sha = sha256_file(expected_zap_jar)
        zap_ref = f"zap:core@{zap_ver}"
        components.append(
            make_component(
                zap_ref,
                "application",
                "org.zaproxy:zap",
                zap_ver,
                zap_sha,
                purl=f"pkg:github/zaproxy/zaproxy@v{zap_ver}",
                license_id="Apache-2.0",
                supplier="ZAP Dev Team",
                properties=[
                    {"name": "opensuite:upstream-archive-sha256", "value": versions["ZAP_SHA256"].lower()},
                ],
            )
        )
        root_deps.append(zap_ref)

        for ejar in sorted((engine_dir / "lib").glob("*.jar")):
            name, ver = parse_jar_name_version(ejar.name)
            ref = f"zap-lib:{ejar.name}"
            components.append(
                make_component(
                    ref,
                    "library",
                    name,
                    ver,
                    sha256_file(ejar),
                    properties=[{"name": "opensuite:engine-file", "value": f"engine/lib/{ejar.name}"}],
                )
            )
            zap_deps.append(ref)

        addon_pins = {
            "commonlib": ("ZAP_ADDON_COMMONLIB", "ZAP_ADDON_COMMONLIB_SHA256"),
            "selenium": ("ZAP_ADDON_SELENIUM", "ZAP_ADDON_SELENIUM_SHA256"),
            "spiderAjax": ("ZAP_ADDON_SPIDERAJAX", "ZAP_ADDON_SPIDERAJAX_SHA256"),
            "ascanrulesBeta": ("ZAP_ADDON_ASCANRULES_BETA", "ZAP_ADDON_ASCANRULES_BETA_SHA256"),
            "pscanrulesBeta": ("ZAP_ADDON_PSCANRULES_BETA", "ZAP_ADDON_PSCANRULES_BETA_SHA256"),
            "replacer": ("ZAP_ADDON_REPLACER", "ZAP_ADDON_REPLACER_SHA256"),
            "scripts": ("ZAP_ADDON_SCRIPTS", "ZAP_ADDON_SCRIPTS_SHA256"),
            "zest": ("ZAP_ADDON_ZEST", "ZAP_ADDON_ZEST_SHA256"),
            "authhelper": ("ZAP_ADDON_AUTHHELPER", "ZAP_ADDON_AUTHHELPER_SHA256"),
            "openapi": ("ZAP_ADDON_OPENAPI", "ZAP_ADDON_OPENAPI_SHA256"),
            "soap": ("ZAP_ADDON_SOAP", "ZAP_ADDON_SOAP_SHA256"),
            "graphql": ("ZAP_ADDON_GRAPHQL", "ZAP_ADDON_GRAPHQL_SHA256"),
        }
        seen_pins: set[str] = set()
        saw_gate = False
        gate_ver_pin = versions["OPENSUITE_GATE_VERSION"]
        for zap_file in sorted((engine_dir / "plugin").glob("*.zap")):
            addon_id = re.sub(r"-(?:release|beta|alpha)-.*$", "", zap_file.name)
            meta, entries = read_zap_addon_meta(zap_file)
            addon_ver = meta.get("version") or "unknown"
            actual_sha = sha256_file(zap_file)
            props = [{"name": "opensuite:plugin-file", "value": zap_file.name}]
            if addon_id in addon_pins:
                ver_key, sha_key = addon_pins[addon_id]
                seen_pins.add(addon_id)
                if addon_ver != versions[ver_key]:
                    raise ValueError(f"Version mismatch for {zap_file.name}: expected {versions[ver_key]}, got {addon_ver}")
                pinned_sha = versions[sha_key].lower()
                props.append({"name": "opensuite:upstream-zap-sha256", "value": pinned_sha})
                if addon_id in {"authhelper", "openapi"}:
                    if actual_sha == pinned_sha:
                        raise ValueError(f"{zap_file.name} still matches unstripped upstream SHA; run StripAddonAi")
                    if any("/llm/" in entry for entry in entries) or "Llm" in meta.get("xml", ""):
                        raise ValueError(f"{zap_file.name} still contains AI/LLM artifacts after stripping")
                    props.append({"name": "opensuite:ai-stripped", "value": "true"})
                elif actual_sha != pinned_sha:
                    raise ValueError(f"Hash mismatch for {zap_file.name}: expected {pinned_sha}, got {actual_sha}")
            elif addon_id == "opensuitegate":
                saw_gate = True
                if addon_ver != gate_ver_pin:
                    raise ValueError(f"opensuitegate version mismatch: expected {gate_ver_pin}, got {addon_ver}")
                props.append({"name": "opensuite:gate-build-host", "value": platform.system().lower()})
            ref = f"zap-addon:{addon_id}@{addon_ver}"
            components.append(
                make_component(
                    ref,
                    "library",
                    f"zap-addon/{addon_id}",
                    addon_ver,
                    actual_sha,
                    license_id="AGPL-3.0-only" if addon_id == "opensuitegate" else "Apache-2.0",
                    supplier=meta.get("author") or "ZAP Dev Team",
                    properties=props,
                )
            )
            zap_deps.append(ref)
        missing_pins = sorted(set(addon_pins) - seen_pins)
        if missing_pins:
            raise FileNotFoundError(f"Missing expected ZAP plugins in {engine_dir / 'plugin'}: {missing_pins}")
        if not saw_gate:
            raise FileNotFoundError(f"Missing Open Suite gate add-on in {engine_dir / 'plugin'}")
    elif not allow_missing_engine:
        raise FileNotFoundError(f"Engine directory is required unless --allow-missing-engine is passed: {engine_dir}")

    # 3. Open Suite's embedded gate add-on source fallback when engine/ is omitted.
    if engine_dir is None or not engine_dir.is_dir():
        gate_ver = versions["OPENSUITE_GATE_VERSION"]
        gate_xml = ROOT / "engine-addon" / "ZapAddOn.xml"
        gate_ref = f"zap-addon:opensuitegate@{gate_ver}"
        components.append(
            make_component(
                gate_ref,
                "library",
                "zap-addon/opensuitegate",
                gate_ver,
                sha256_file(gate_xml),
                license_id="AGPL-3.0-only",
                supplier="Open Suite",
            )
        )
        root_deps.append(gate_ref)

    # 4. Bundled Java runtimes, Chromium browsers, ChromeDriver, and AppImage tooling.
    jdk_ver = versions["JDK_VERSION"]
    jdk_major = jdk_ver.split(".", 1)[0]
    jdk_tag = jdk_ver.replace("+", "%2B")
    for arch, sha_key in [
        ("linux-x64", "JDK_SHA256"),
        ("macos-arm64", "JDK_SHA256_MAC_ARM"),
        ("windows-x64", "JDK_SHA256_WINDOWS"),
    ]:
        ref = f"runtime:temurin-{arch}@{jdk_ver}"
        components.append(
            make_component(
                ref,
                "platform",
                f"temurin-jdk-{arch}",
                jdk_ver,
                versions[sha_key],
                purl=f"pkg:github/adoptium/temurin{jdk_major}-binaries@jdk-{jdk_tag}?arch={arch}",
                license_id="GPL-2.0-with-classpath-exception",
                supplier="Eclipse Adoptium",
            )
        )
        root_deps.append(ref)

    for plat, rev_key, csha_key, dsha_key in [
        ("linux-x64", "CHROMIUM_REVISION", "CHROMIUM_CHROME_SHA256", "CHROMIUM_DRIVER_SHA256"),
        ("macos-arm64", "CHROMIUM_REVISION_MAC_ARM", "CHROMIUM_CHROME_SHA256_MAC_ARM", "CHROMIUM_DRIVER_SHA256_MAC_ARM"),
        ("windows-x64", "CHROMIUM_REVISION_WINDOWS", "CHROMIUM_CHROME_SHA256_WINDOWS", "CHROMIUM_DRIVER_SHA256_WINDOWS"),
    ]:
        rev = versions[rev_key]
        cref = f"browser:chromium-{plat}@{rev}"
        dref = f"browser:chromedriver-{plat}@{rev}"
        components.append(
            make_component(
                cref,
                "application",
                f"chromium-{plat}",
                rev,
                versions[csha_key],
                license_id="BSD-3-Clause",
                supplier="The Chromium Authors",
            )
        )
        components.append(
            make_component(
                dref,
                "application",
                f"chromedriver-{plat}",
                rev,
                versions[dsha_key],
                license_id="BSD-3-Clause",
                supplier="The Chromium Authors",
            )
        )
        root_deps.extend([cref, dref])

    ait_ver = versions["APPIMAGETOOL_VERSION"]
    ait_ref = f"tool:appimagetool-x86_64@{ait_ver}"
    components.append(
        make_component(
            ait_ref,
            "application",
            "appimagetool-x86_64",
            ait_ver,
            versions["APPIMAGETOOL_SHA256"],
            purl=f"pkg:github/AppImage/appimagetool@{ait_ver}",
            license_id="MIT",
        )
    )
    rt_ref = "tool:appimage-type2-runtime@continuous"
    components.append(
        make_component(
            rt_ref,
            "library",
            "appimage-type2-runtime-x86_64",
            "continuous",
            versions["APPIMAGE_RUNTIME_SHA256"],
            purl="pkg:github/AppImage/type2-runtime@continuous",
            license_id="MIT",
        )
    )
    root_deps.extend([ait_ref, rt_ref])

    dependencies = [{"ref": "opensuite", "dependsOn": root_deps}]
    if zap_deps:
        dependencies.append({"ref": f"zap:core@{versions['ZAP_VERSION']}", "dependsOn": zap_deps})

    serial = uuid.uuid5(UUID_NAMESPACE, f"release/{version}/{commit}")
    metadata: dict = {
        "timestamp": timestamp_iso(version),
        "tools": {
            "components": [
                {
                    "type": "application",
                    "name": "tools/generate-sbom.py",
                    "version": "1",
                }
            ]
        },
        "component": {
            "bom-ref": "opensuite",
            "type": "application",
            "name": "open-suite",
            "version": version,
            "licenses": [{"license": {"id": "AGPL-3.0-only"}}],
            "purl": f"pkg:github/scottsturrock/open-suite@{commit}" if commit else None,
        },
    }
    if not commit:
        metadata["component"].pop("purl")

    return {
        "$schema": "http://cyclonedx.org/schema/bom-1.5.schema.json",
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": f"urn:uuid:{serial}",
        "version": 1,
        "metadata": metadata,
        "components": components,
        "dependencies": dependencies,
    }


def verify_sbom(bom: dict, *, require_engine: bool) -> list[str]:
    versions = parse_versions(ROOT / "tools" / "versions")
    errors: list[str] = []
    if bom.get("bomFormat") != "CycloneDX":
        errors.append("bomFormat must be CycloneDX")
    if bom.get("specVersion") != "1.5":
        errors.append("specVersion must be 1.5")
    if bom.get("version") != 1:
        errors.append("version must be 1")
    serial = str(bom.get("serialNumber", ""))
    if not serial.startswith("urn:uuid:"):
        errors.append("serialNumber must be urn:uuid:...")
    else:
        try:
            uuid.UUID(serial.removeprefix("urn:uuid:"))
        except ValueError:
            errors.append(f"serialNumber contains invalid UUID: {serial}")

    meta = bom.get("metadata", {})
    if not ISO_UTC_RE.fullmatch(str(meta.get("timestamp", ""))):
        errors.append("metadata.timestamp must be ISO-8601 UTC (YYYY-MM-DDTHH:MM:SSZ)")
    meta_comp = meta.get("component", {})
    if meta_comp.get("name") != "open-suite" or not meta_comp.get("version"):
        errors.append("metadata.component must identify open-suite with version")
    if meta_comp.get("licenses") != [{"license": {"id": "AGPL-3.0-only"}}]:
        errors.append("metadata.component must declare AGPL-3.0-only license")

    comps = bom.get("components", [])
    if not comps:
        errors.append("components list must not be empty")
    refs: set[str] = {meta_comp.get("bom-ref", "opensuite")}
    by_name: dict[str, dict] = {}
    for idx, c in enumerate(comps):
        ref = c.get("bom-ref")
        name = c.get("name")
        if not ref or not name or not c.get("version") or not c.get("type"):
            errors.append(f"component[{idx}] missing bom-ref, type, name, or version")
            continue
        if ref in refs:
            errors.append(f"duplicate bom-ref: {ref}")
        refs.add(ref)
        by_name[name] = c
        hashes = c.get("hashes", [])
        if not hashes or not any(h.get("alg") == "SHA-256" and HEX64_RE.fullmatch(h.get("content", "")) for h in hashes):
            errors.append(f"component {ref} missing valid 64-hex SHA-256 hash")

    expected_versions = {
        "org.bouncycastle:bcprov-jdk18on": versions["BOUNCYCASTLE_VERSION"],
        "org.bouncycastle:bcpkix-jdk18on": versions["BOUNCYCASTLE_VERSION"],
        "org.bouncycastle:bcutil-jdk18on": versions["BOUNCYCASTLE_VERSION"],
        "org.brotli:dec": versions["BROTLI_DEC_VERSION"],
        "temurin-jdk-linux-x64": versions["JDK_VERSION"],
        "temurin-jdk-macos-arm64": versions["JDK_VERSION"],
        "temurin-jdk-windows-x64": versions["JDK_VERSION"],
        "chromium-linux-x64": versions["CHROMIUM_REVISION"],
        "chromium-macos-arm64": versions["CHROMIUM_REVISION_MAC_ARM"],
        "chromium-windows-x64": versions["CHROMIUM_REVISION_WINDOWS"],
        "appimagetool-x86_64": versions["APPIMAGETOOL_VERSION"],
        "appimage-type2-runtime-x86_64": "continuous",
        "zap-addon/opensuitegate": versions["OPENSUITE_GATE_VERSION"],
    }
    if require_engine:
        expected_versions.update({
            "org.zaproxy:zap": versions["ZAP_VERSION"],
            "zap-addon/commonlib": versions["ZAP_ADDON_COMMONLIB"],
            "zap-addon/selenium": versions["ZAP_ADDON_SELENIUM"],
            "zap-addon/spiderAjax": versions["ZAP_ADDON_SPIDERAJAX"],
            "zap-addon/ascanrulesBeta": versions["ZAP_ADDON_ASCANRULES_BETA"],
            "zap-addon/pscanrulesBeta": versions["ZAP_ADDON_PSCANRULES_BETA"],
            "zap-addon/replacer": versions["ZAP_ADDON_REPLACER"],
            "zap-addon/scripts": versions["ZAP_ADDON_SCRIPTS"],
            "zap-addon/zest": versions["ZAP_ADDON_ZEST"],
            "zap-addon/authhelper": versions["ZAP_ADDON_AUTHHELPER"],
            "zap-addon/openapi": versions["ZAP_ADDON_OPENAPI"],
            "zap-addon/soap": versions["ZAP_ADDON_SOAP"],
            "zap-addon/graphql": versions["ZAP_ADDON_GRAPHQL"],
        })

    for comp_name, exp_ver in expected_versions.items():
        if comp_name not in by_name:
            errors.append(f"missing expected component: {comp_name}")
        elif by_name[comp_name].get("version") != exp_ver:
            errors.append(f"component {comp_name} version {by_name[comp_name].get('version')} != tools/versions {exp_ver}")

    for dep in bom.get("dependencies", []):
        if dep.get("ref") not in refs:
            errors.append(f"dependency ref unknown: {dep.get('ref')}")
        for child in dep.get("dependsOn", []):
            if child not in refs:
                errors.append(f"dependency target unknown: {child}")
    return errors


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate and validate Open Suite CycloneDX 1.5 SBOM.")
    ap.add_argument("--version", default="dev", help="Release version identifier (YYYYMMDD-HHMMSS)")
    ap.add_argument("--commit", default="", help="Git commit SHA built for the release")
    ap.add_argument("--lib-dir", type=Path, default=ROOT / "lib")
    ap.add_argument("--engine-dir", type=Path, default=ROOT / "engine")
    ap.add_argument("--allow-missing-engine", action="store_true")
    ap.add_argument("--out", type=Path, help="Output CycloneDX JSON path")
    ap.add_argument("--verify", type=Path, nargs="?", const=Path("."), help="Validate generated or existing SBOM JSON file")
    args = ap.parse_args()

    if args.verify and not args.out:
        target = args.verify
        bom = json.loads(target.read_text(encoding="utf-8"))
        errs = verify_sbom(bom, require_engine=not args.allow_missing_engine)
        if errs:
            for e in errs:
                print(f"SBOM ERROR: {e}", file=sys.stderr)
            return 1
        print(f"SBOM valid: {len(bom['components'])} components verified ({target})")
        return 0

    engine = args.engine_dir if args.engine_dir.is_dir() else None
    bom = build_sbom(args.version, args.commit, args.lib_dir, engine, args.allow_missing_engine)
    errs = verify_sbom(bom, require_engine=not args.allow_missing_engine)
    if errs:
        for e in errs:
            print(f"SBOM ERROR: {e}", file=sys.stderr)
        return 1

    text = json.dumps(bom, indent=2, sort_keys=False) + "\n"
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
        print(f"Wrote {args.out} ({len(bom['components'])} components)")
        if args.verify is not None:
            checked = json.loads(args.out.read_text(encoding="utf-8"))
            errs = verify_sbom(checked, require_engine=not args.allow_missing_engine)
            if errs:
                for e in errs:
                    print(f"SBOM ERROR: {e}", file=sys.stderr)
                return 1
            print(f"SBOM valid: {len(checked['components'])} components verified ({args.out})")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
