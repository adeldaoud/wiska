"""
Install/uninstall Windows Explorer context menu for LocalWisper.
Requires administrator privileges.

Usage:
    python install_context_menu.py install
    python install_context_menu.py uninstall
"""
import sys, os, winreg

EXTENSIONS = [".mp3", ".wav", ".m4a", ".ogg", ".flac", ".webm", ".wma", ".aac"]
MENU_NAME = "TranscribeWithLocalWisper"
MENU_LABEL = "Transcribe with LocalWisper"

def get_python_path():
    return sys.executable

def get_cli_command():
    python = get_python_path()
    src_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'src'))
    return f'cmd /c "set PYTHONPATH={src_dir}&& "{python}" -c "from file_transcriber.cli import run_cli; run_cli()" transcribe "%1""'

def install():
    command = get_cli_command()
    for ext in EXTENSIONS:
        key_path = f"SystemFileAssociations\\{ext}\\shell\\{MENU_NAME}"
        try:
            key = winreg.CreateKey(winreg.HKEY_CLASSES_ROOT, key_path)
            winreg.SetValue(key, "", winreg.REG_SZ, MENU_LABEL)
            winreg.CloseKey(key)
            cmd_key = winreg.CreateKey(winreg.HKEY_CLASSES_ROOT, f"{key_path}\\command")
            winreg.SetValue(cmd_key, "", winreg.REG_SZ, command)
            winreg.CloseKey(cmd_key)
            print(f"Installed context menu for {ext}")
        except PermissionError:
            print("Error: Administrator privileges required.")
            sys.exit(1)
    print("Context menu installed successfully.")

def uninstall():
    for ext in EXTENSIONS:
        key_path = f"SystemFileAssociations\\{ext}\\shell\\{MENU_NAME}"
        try:
            winreg.DeleteKey(winreg.HKEY_CLASSES_ROOT, f"{key_path}\\command")
            winreg.DeleteKey(winreg.HKEY_CLASSES_ROOT, key_path)
            print(f"Removed context menu for {ext}")
        except FileNotFoundError:
            pass
        except PermissionError:
            print("Error: Administrator privileges required.")
            sys.exit(1)
    print("Context menu uninstalled.")

if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("install", "uninstall"):
        print("Usage: python install_context_menu.py [install|uninstall]")
        sys.exit(1)
    if sys.argv[1] == "install":
        install()
    else:
        uninstall()
