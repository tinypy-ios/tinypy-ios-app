import plistlib
import subprocess
import sys
from pathlib import Path

SIGNING = Path(__file__).resolve().parents[1] / "signing"


def test_ota_manifest_names_signed_ipa(tmp_path):
    base = "https://example.invalid/tinypy"
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            (
                "import sys; from pathlib import Path; from release import write_ota; "
                "write_ota(Path(sys.argv[1]), sys.argv[2], "
                "{'CFBundleIdentifier': 'app.tinypy.ios', 'CFBundleVersion': '1'})"
            ),
            str(tmp_path),
            base,
        ],
        cwd=SIGNING,
        check=True,
    )
    manifest = plistlib.loads((tmp_path / "manifest.plist").read_bytes())
    assert manifest["items"][0]["assets"] == [
        {"kind": "software-package", "url": f"{base}/TinyPY.ipa"}
    ]
    install_page = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert "manifest.plist" in install_page
    assert "Fcitx5.ipa" not in install_page
