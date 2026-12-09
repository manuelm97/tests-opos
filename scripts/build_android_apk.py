from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from PIL import Image

PROJECT_ROOT = Path(r"C:\wamp64\www\oposiciones_c1_informatica")
sys.path.insert(0, str(PROJECT_ROOT))

import app as flask_app_mod
import db

SCRATCH_TOOLS = Path(r"C:\Users\mmosc\.gemini\antigravity\brain\4785c956-662a-42d4-b29b-ff14894263b6\scratch\android_tools")
JDK_DIR = SCRATCH_TOOLS / "jdk17"
SDK_DIR = PROJECT_ROOT / ".asdk"
BUILD_TOOLS = SDK_DIR / "build-tools" / "34.0.0"
ANDROID_JAR = SDK_DIR / "platforms" / "android-34" / "android.jar"

ANDROID_DIR = PROJECT_ROOT / "android_app"
BUILD_DIR = ANDROID_DIR / "build"
RES_DIR = ANDROID_DIR / "res"
ASSETS_DIR = ANDROID_DIR / "assets"
KEYSTORE_PATH = ANDROID_DIR / "release.keystore"
OUTPUT_APK = PROJECT_ROOT / "data" / "Oposiciones_C1_Informatica.apk"


def run_step(cmd: list[str], env: dict[str, str], desc: str) -> None:
    print(f"==> {desc}")
    res = subprocess.run(cmd, env=env, capture_output=True, text=True)
    if res.returncode != 0:
        print("CMD:", " ".join(cmd))
        print("STDOUT:", res.stdout[-2000:])
        print("STDERR:", res.stderr[-2000:])
        raise SystemExit(f"Failed step: {desc}")


def generate_mipmap_icons() -> None:
    src = Image.open(PROJECT_ROOT / "static" / "icon-512.png").convert("RGBA")
    densities = {
        "mipmap-mdpi": 48,
        "mipmap-hdpi": 72,
        "mipmap-xhdpi": 96,
        "mipmap-xxhdpi": 144,
        "mipmap-xxxhdpi": 192,
    }
    for folder, px in densities.items():
        d = RES_DIR / folder
        d.mkdir(parents=True, exist_ok=True)
        src.resize((px, px), Image.Resampling.LANCZOS).save(d / "ic_launcher.png")


def build_embedded_html() -> None:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    lan_ip = flask_app_mod.detect_lan_ip()
    pc_url = f"http://{lan_ip}:5050"

    bank = db.export_full_bank(db.DEFAULT_DB_PATH)
    sessions, deleted_uuids = db.export_completed_sessions(db.DEFAULT_DB_PATH)
    bootstrap = {
        "pc_url": pc_url,
        "is_android_apk": True,
        "exported_at": db.datetime.now().isoformat(timespec="seconds"),
        "bank": bank,
        "sessions": sessions,
        "deleted_uuids": deleted_uuids,
    }
    bootstrap_json = json.dumps(bootstrap, ensure_ascii=False).replace("</", "<\\/")

    static_dir = PROJECT_ROOT / "static"
    inline_css = (static_dir / "styles.css").read_text(encoding="utf-8")
    inline_js = (static_dir / "app.js").read_text(encoding="utf-8").replace("</script>", "<\\/script>")

    flask_instance = flask_app_mod.create_app()
    with flask_instance.app_context():
        from flask import render_template

        html = render_template(
            "index.html",
            inline_css=inline_css,
            inline_js=inline_js,
            offline_bootstrap_json=bootstrap_json,
        )

    (ASSETS_DIR / "index.html").write_text(html, encoding="utf-8")
    print(f"Embedded offline asset index.html built ({len(html):,} chars, default PC URL: {pc_url})")


def main() -> None:
    env = os.environ.copy()
    env["JAVA_HOME"] = str(JDK_DIR)
    env["PATH"] = f"{JDK_DIR / 'bin'};{BUILD_TOOLS};{env.get('PATH', '')}"

    if BUILD_DIR.exists():
        shutil.rmtree(BUILD_DIR)
    (BUILD_DIR / "compiled_res").mkdir(parents=True)
    (BUILD_DIR / "gen").mkdir(parents=True)
    (BUILD_DIR / "classes").mkdir(parents=True)
    (BUILD_DIR / "dex").mkdir(parents=True)

    generate_mipmap_icons()
    build_embedded_html()

    aapt2 = str(BUILD_TOOLS / "aapt2.exe")
    javac = str(JDK_DIR / "bin" / "javac.exe")
    keytool = str(JDK_DIR / "bin" / "keytool.exe")
    d8 = str(BUILD_TOOLS / "d8.bat")
    zipalign = str(BUILD_TOOLS / "zipalign.exe")
    apksigner = str(BUILD_TOOLS / "apksigner.bat")

    # 1. Compile Android resources
    res_zip = BUILD_DIR / "compiled_res" / "res.zip"
    run_step([aapt2, "compile", "--dir", str(RES_DIR), "-o", str(res_zip)], env, "Compile Android resources (aapt2)")

    # 2. Link resources + assets + manifest into base APK + R.java
    base_apk = BUILD_DIR / "base.apk"
    run_step(
        [
            aapt2,
            "link",
            "-o",
            str(base_apk),
            "-I",
            str(ANDROID_JAR),
            "--manifest",
            str(ANDROID_DIR / "AndroidManifest.xml"),
            "--java",
            str(BUILD_DIR / "gen"),
            "-A",
            str(ASSETS_DIR),
            str(res_zip),
        ],
        env,
        "Link resources, manifest and assets (aapt2)",
    )

    # 3. Compile Java sources (MainActivity.java + generated R.java)
    java_files = [str(p) for p in (ANDROID_DIR / "src").rglob("*.java")] + [
        str(p) for p in (BUILD_DIR / "gen").rglob("*.java")
    ]
    run_step(
        [
            javac,
            "--release",
            "11",
            "-classpath",
            str(ANDROID_JAR),
            "-d",
            str(BUILD_DIR / "classes"),
            *java_files,
        ],
        env,
        "Compile Java sources (javac)",
    )

    # 4. Convert .class files to classes.dex (d8)
    class_files = [str(p) for p in (BUILD_DIR / "classes").rglob("*.class")]
    run_step(
        [
            d8,
            "--min-api",
            "24",
            "--lib",
            str(ANDROID_JAR),
            "--output",
            str(BUILD_DIR / "dex"),
            *class_files,
        ],
        env,
        "Build Dalvik bytecode (d8)",
    )

    # 5. Add classes.dex into APK archive
    unsigned_apk = BUILD_DIR / "unsigned.apk"
    shutil.copy2(base_apk, unsigned_apk)
    with zipfile.ZipFile(unsigned_apk, "a", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(BUILD_DIR / "dex" / "classes.dex", arcname="classes.dex")

    # 6. Align APK (zipalign)
    aligned_apk = BUILD_DIR / "aligned.apk"
    run_step([zipalign, "-f", "-p", "4", str(unsigned_apk), str(aligned_apk)], env, "Zipalign APK")

    # 7. Generate signing keystore once (consistent key across rebuilds so Android updates cleanly)
    if not KEYSTORE_PATH.exists():
        run_step(
            [
                keytool,
                "-genkeypair",
                "-v",
                "-keystore",
                str(KEYSTORE_PATH),
                "-storepass",
                "c1opos2026",
                "-keypass",
                "c1opos2026",
                "-alias",
                "c1opos",
                "-keyalg",
                "RSA",
                "-keysize",
                "2048",
                "-validity",
                "10000",
                "-dname",
                "CN=Oposiciones C1 Informatica, OU=IAAP, O=Andalucia, C=ES",
            ],
            env,
            "Generate APK signing keystore",
        )

    # 8. Sign APK (v1 + v2 + v3 via apksigner)
    OUTPUT_APK.parent.mkdir(parents=True, exist_ok=True)
    run_step(
        [
            apksigner,
            "sign",
            "--ks",
            str(KEYSTORE_PATH),
            "--ks-pass",
            "pass:c1opos2026",
            "--key-pass",
            "pass:c1opos2026",
            "--ks-key-alias",
            "c1opos",
            "--out",
            str(OUTPUT_APK),
            str(aligned_apk),
        ],
        env,
        "Sign APK (apksigner)",
    )

    # 9. Verify signature
    run_step([apksigner, "verify", "--verbose", str(OUTPUT_APK)], env, "Verify APK signature")

    size_kb = OUTPUT_APK.stat().st_size / 1024
    print(f"\nSUCCESS! Signed Android APK built: {OUTPUT_APK} ({size_kb:.1f} KB)")


if __name__ == "__main__":
    main()
