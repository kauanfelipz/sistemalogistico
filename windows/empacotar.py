"""Gera o instalador x64 com CPython embarcado, wheels Windows e NSIS."""
import argparse
import os
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULES = """
acesso_rede armazenamento_loja assistente_os backup_loja certificado_fiscal comissoes
configuracao_fiscal danfe_nfe emissao_fiscal entradas_fiscais faturamento fiscal historico_fiscal
identidade impressora loja ordem_documento plataforma_loja relatorio_comissoes whatsapp_orcamento
""".split()


def build(embedded, wheels, output):
    compiler = os.getenv("MAKENSIS", "makensis")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temporary:
        payload = Path(temporary) / "payload"
        runtime, app = payload / "runtime", payload / "app"
        app.mkdir(parents=True)
        with zipfile.ZipFile(embedded) as archive:
            archive.extractall(runtime)
        packages = runtime / "Lib" / "site-packages"
        subprocess.run([os.sys.executable, "-m", "pip", "install", "--no-index", "--no-compile",
                        "--only-binary=:all:", "--platform", "win_amd64", "--implementation", "cp",
                        "--python-version", "3.13", "--abi", "cp313", "--find-links", str(wheels),
                        "--target", str(packages), "-r", str(ROOT / "requirements.txt"),
                        "pywin32", "tzdata"], check=True)
        shutil.copy2(packages / "pywin32_system32/pywintypes313.dll", runtime)
        (runtime / "python313._pth").write_text(
            "python313.zip\n.\n../app\nLib/site-packages\nLib/site-packages/win32\nLib/site-packages/win32/lib\n",
            encoding="ascii")
        for name in MODULES:
            shutil.copy2(ROOT / (name + ".py"), app)
        shutil.copytree(ROOT / "public", app / "public")
        shutil.copy2(ROOT / "windows/iniciar.py", app)
        flag = "/" if os.name == "nt" else "-"
        base = [compiler, flag + "V2", flag + "DPAYLOAD=" + str(payload)]
        script = str(ROOT / "windows/loja.nsi")
        subprocess.run([*base, flag + "DLAUNCHER", script], check=True)
        subprocess.run([*base, flag + "DOUTPUT=" + str(output.resolve()), script], check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("embedded", type=Path)
    parser.add_argument("wheels", type=Path)
    parser.add_argument("--output", type=Path, default=ROOT / "dist/Instalar-Loja-Windows-x64.exe")
    args = parser.parse_args()
    build(args.embedded, args.wheels, args.output)
