"""
Install/uninstall Windows Explorer context menu for Wiska.
Requires administrator privileges.

Usage:
    python install_context_menu.py install
    python install_context_menu.py uninstall
"""
import sys, os, winreg

EXTENSIONS = [".mp3", ".wav", ".m4a", ".ogg", ".flac", ".webm", ".wma", ".aac"]
MENU_NAME = "TranscribeWithWiska"
MENU_LABEL = "Transcribe with Wiska"
LEGACY_MENU_NAME = "TranscribeWithLocalWisper"

def get_python_path():
    return sys.executable

def get_cli_command():
    python = get_python_path()
    wrapper = os.path.abspath(os.path.join(os.path.dirname(__file__), 'wiska_cli.py'))
    return f'"{python}" "{wrapper}" transcribe "%1"'

def install():
    # Remove the old product-named key during upgrades so Explorer never shows
    # duplicate Wiska/LocalWisper entries. Missing legacy keys are normal.
    _uninstall_menu(LEGACY_MENU_NAME, quiet=True)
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

def _uninstall_menu(menu_name, quiet=False):
    for ext in EXTENSIONS:
        key_path = f"SystemFileAssociations\\{ext}\\shell\\{menu_name}"
        try:
            winreg.DeleteKey(winreg.HKEY_CLASSES_ROOT, f"{key_path}\\command")
            winreg.DeleteKey(winreg.HKEY_CLASSES_ROOT, key_path)
            if not quiet:
                print(f"Removed context menu for {ext}")
        except FileNotFoundError:
            pass
        except PermissionError:
            print("Error: Administrator privileges required.")
            sys.exit(1)

def uninstall():
    _uninstall_menu(MENU_NAME)
    _uninstall_menu(LEGACY_MENU_NAME, quiet=True)
    print("Context menu uninstalled.")

if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("install", "uninstall"):
        print("Usage: python install_context_menu.py [install|uninstall]")
        sys.exit(1)
    if sys.argv[1] == "install":
        install()
    else:
        uninstall()
