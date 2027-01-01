#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
RobloxRemover — полное удаление Roblox с компьютера (Windows).

Программа сама определяет текущего пользователя Windows и строит пути к папкам
Roblox, поэтому работает на любом компьютере: у пользователя Vasya это будет
C:\\Users\\Vasya\\AppData\\Local\\Roblox\\, у пользователя Admin —
C:\\Users\\Admin\\AppData\\Local\\Roblox\\.

Что делает:
  1. Останавливает процессы Roblox.
  2. Удаляет папки Roblox в профиле пользователя (AppData\\Local, Roaming,
     LocalLow, пакеты Microsoft Store), ярлыки на рабочем столе и в меню «Пуск».
  3. Удаляет записи Roblox из реестра и пакет Roblox из Microsoft Store.

Запуск:
  RobloxRemover.exe             — удаление с подтверждением
  RobloxRemover.exe --dry-run   — только показать, что будет удалено (ничего не удаляет)
"""

import ctypes
import getpass
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

if sys.platform != "win32":
    sys.exit("Эта программа работает только в Windows.")

import winreg  # noqa: E402  (есть только в Windows)

# ---------------------------------------------------------------------------
# Константы
# ---------------------------------------------------------------------------

# Стандартные папки Windows (CSIDL)
CSIDL_DESKTOPDIRECTORY = 0x0010          # рабочий стол пользователя
CSIDL_COMMON_PROGRAMS = 0x0017           # общее меню «Пуск»
CSIDL_COMMON_DESKTOPDIRECTORY = 0x0019   # общий рабочий стол
CSIDL_LOCAL_APPDATA = 0x001C             # C:\Users\<имя>\AppData\Local
CSIDL_PROFILE = 0x0028                   # C:\Users\<имя>

ROBLOX_PROCESSES = (
    "RobloxPlayerBeta.exe",
    "RobloxStudioBeta.exe",
    "RobloxPlayerLauncher.exe",
    "RobloxStudioLauncher.exe",
    "RobloxPlayer.exe",
    "RobloxStudio.exe",
)

UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"

# Чтобы вывод PowerShell (кириллица) читался как UTF-8
PS_UTF8 = "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "

_PACKAGE_RE = re.compile(r"^[A-Za-z0-9._-]+$")


# ---------------------------------------------------------------------------
# Мелкие помощники
# ---------------------------------------------------------------------------

def log(text=""):
    print(text, flush=True)


def setup_console():
    """Чтобы русский текст корректно отображался в консоли Windows."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    try:
        ctypes.windll.kernel32.SetConsoleTitleW("Удаление Roblox")
    except Exception:
        pass


def pause():
    try:
        input("Нажмите Enter, чтобы закрыть окно...")
    except (EOFError, KeyboardInterrupt):
        pass


def confirm(question):
    log(question)
    try:
        answer = input("Ваш ответ (YES — удалить, Enter — отмена): ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return False
    return answer in ("yes", "y", "да", "д")


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def is_roblox_name(name):
    """Относится ли имя файла / папки / ключа реестра к Roblox."""
    return name.lower().startswith("roblox")


def is_safe_to_delete(path):
    """Защита: удалять можно только объекты, чьё имя точно относится к Roblox."""
    try:
        full = Path(os.path.abspath(path))
    except Exception:
        return False
    # Не даём удалить собственную папку сборки, если она названа RobloxRemover
    # и лежит, например, рядом на рабочем столе.
    if getattr(sys, "frozen", False):
        try:
            app_dir = Path(sys.executable).resolve().parent
            if os.path.normcase(str(full.resolve())) == os.path.normcase(str(app_dir)):
                return False
        except Exception:
            pass
    return full.is_absolute() and len(full.parts) >= 3 and is_roblox_name(full.name)


def norm_key(path):
    """Ключ для сравнения путей без учёта регистра."""
    return os.path.normcase(os.path.abspath(path))


def list_dir(path):
    """Содержимое папки; пустой список, если её нет или нет доступа."""
    try:
        return sorted(Path(path).iterdir())
    except Exception:
        return []


_shell32 = ctypes.windll.shell32
_shell32.SHGetFolderPathW.argtypes = [
    ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint, ctypes.c_wchar_p,
]
_shell32.SHGetFolderPathW.restype = ctypes.c_long


def known_folder(csidl):
    """Путь к стандартной папке Windows (учитывает перенос, например, рабочего стола в OneDrive)."""
    buf = ctypes.create_unicode_buffer(260)
    try:
        if _shell32.SHGetFolderPathW(None, csidl, None, 0, buf) == 0 and buf.value:
            return Path(buf.value)
    except Exception:
        pass
    return None


def run_hidden(command, timeout=120):
    """Запускает внешнюю команду без окна. Возвращает (код возврата, вывод)."""
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return result.returncode, (result.stdout or "") + (result.stderr or "")
    except Exception as exc:
        return -1, str(exc)


# ---------------------------------------------------------------------------
# Определение пользователя
# ---------------------------------------------------------------------------

def detect_user():
    """Определяет текущего пользователя, его профиль и папку AppData\\Local."""
    try:
        user = getpass.getuser()
    except Exception:
        user = os.environ.get("USERNAME", "неизвестно")

    profile = known_folder(CSIDL_PROFILE)
    if profile is None or not profile.is_dir():
        profile = Path.home()

    local_appdata = known_folder(CSIDL_LOCAL_APPDATA)
    if local_appdata is None or not local_appdata.is_dir():
        env_value = os.environ.get("LOCALAPPDATA")
        local_appdata = Path(env_value) if env_value and Path(env_value).is_dir() else None
    if local_appdata is None:
        local_appdata = profile / "AppData" / "Local"

    return user, profile, local_appdata


def find_other_profiles(current_profile):
    """Ищет папки Roblox в профилях других пользователей (C:\\Users\\*)."""
    users_root = Path(os.environ.get("SystemDrive", "C:") + "\\Users")
    current = norm_key(current_profile)
    found = []
    for candidate in list_dir(users_root):
        if not candidate.is_dir() or norm_key(candidate) == current:
            continue
        if (candidate / "AppData" / "Local" / "Roblox").is_dir():
            found.append(candidate)
    return found


# ---------------------------------------------------------------------------
# Поиск объектов Roblox
# ---------------------------------------------------------------------------

class Targets:
    """Всё, что найдено и подлежит удалению."""

    def __init__(self):
        self.folders = []      # папки
        self.shortcuts = []    # ярлыки (.lnk)
        self.reg_keys = []     # ключи реестра: (куст, путь)
        self.reg_values = []   # параметры реестра: (куст, путь ключа, имя параметра)
        self.appx = []         # пакеты Microsoft Store

    def __bool__(self):
        return bool(self.folders or self.shortcuts or self.reg_keys
                    or self.reg_values or self.appx)

    def merge(self, other):
        self.folders.extend(other.folders)
        self.shortcuts.extend(other.shortcuts)
        self.reg_keys.extend(other.reg_keys)
        self.reg_values.extend(other.reg_values)
        self.appx.extend(other.appx)


def collect_profile(profile, local_appdata, desktop, with_system):
    """Ищет папки и ярлыки Roblox в одном профиле пользователя."""
    targets = Targets()
    seen_folders = set()
    seen_links = set()

    def add_folder(path):
        key = norm_key(path)
        if key in seen_folders or not path.is_dir() or not is_safe_to_delete(path):
            return
        seen_folders.add(key)
        targets.folders.append(path)

    # 1) Основная папка: C:\Users\<имя>\AppData\Local\Roblox
    add_folder(local_appdata / "Roblox")

    # 2) Другие папки Roblox в AppData (Local, Roaming, LocalLow)
    for root in dict.fromkeys((
        local_appdata,
        profile / "AppData" / "Local",
        profile / "AppData" / "Roaming",
        profile / "AppData" / "LocalLow",
    )):
        for child in list_dir(root):
            if is_roblox_name(child.name):
                add_folder(child)

    # 3) Пакеты Roblox из Microsoft Store: AppData\Local\Packages\ROBLOXCORPORATION.ROBLOX_...
    for child in list_dir(local_appdata / "Packages"):
        if is_roblox_name(child.name):
            add_folder(child)

    # 4) Ярлыки на рабочем столе и в меню «Пуск»
    shortcut_dirs = [
        desktop,
        profile / "AppData" / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs",
    ]
    if with_system:
        shortcut_dirs.append(
            known_folder(CSIDL_COMMON_DESKTOPDIRECTORY)
            or Path(os.environ.get("PUBLIC", r"C:\Users\Public")) / "Desktop"
        )
        shortcut_dirs.append(
            known_folder(CSIDL_COMMON_PROGRAMS)
            or Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData"))
            / "Microsoft" / "Windows" / "Start Menu" / "Programs"
        )
    for folder in dict.fromkeys(shortcut_dirs):
        for child in list_dir(folder):
            if child.is_file() and child.suffix.lower() == ".lnk" and is_roblox_name(child.stem):
                key = norm_key(child)
                if key not in seen_links:
                    seen_links.add(key)
                    targets.shortcuts.append(child)
            elif child.is_dir() and is_roblox_name(child.name):
                add_folder(child)  # папка «Roblox Corporation» в меню «Пуск»

    return targets


def scan_system_folders():
    """Папки Roblox в общих местах (для их удаления нужны права администратора)."""
    folders = []
    for env_name in ("ProgramData", "ProgramFiles", "ProgramFiles(x86)"):
        root = os.environ.get(env_name)
        if not root:
            continue
        for child in list_dir(root):
            if child.is_dir() and is_roblox_name(child.name):
                folders.append(child)
    return folders


def enum_subkeys(hive, subkey):
    names = []
    try:
        with winreg.OpenKey(hive, subkey) as key:
            index = 0
            while True:
                try:
                    names.append(winreg.EnumKey(key, index))
                except OSError:
                    break
                index += 1
    except OSError:
        pass
    return names


def enum_values(hive, subkey):
    items = []
    try:
        with winreg.OpenKey(hive, subkey) as key:
            index = 0
            while True:
                try:
                    name, data, _kind = winreg.EnumValue(key, index)
                except OSError:
                    break
                items.append((name, str(data)))
                index += 1
    except OSError:
        pass
    return items


def get_reg_str(hive, subkey, name):
    try:
        with winreg.OpenKey(hive, subkey) as key:
            value, _kind = winreg.QueryValueEx(key, name)
        return str(value)
    except OSError:
        return ""


def scan_registry():
    """Ищет ключи и параметры реестра, связанные с Roblox."""
    keys, values = [], []

    # (куст, путь, проверять ли DisplayName) — DisplayName нужен для ключей удаления,
    # которые называются GUID-ом или именем пакета.
    places = [
        (winreg.HKEY_CURRENT_USER, r"Software", False),
        (winreg.HKEY_CURRENT_USER, r"Software\Classes", False),
        (winreg.HKEY_CURRENT_USER, UNINSTALL_KEY, True),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE", False),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node", False),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Classes", False),
        (winreg.HKEY_LOCAL_MACHINE, UNINSTALL_KEY, True),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall", True),
    ]
    for hive, subkey, by_display_name in places:
        for name in enum_subkeys(hive, subkey):
            full = subkey + "\\" + name
            display = get_reg_str(hive, full, "DisplayName") if by_display_name else ""
            if is_roblox_name(name) or "roblox" in display.lower():
                keys.append((hive, full))

    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for name, data in enum_values(hive, RUN_KEY):
            if "roblox" in data.lower():
                values.append((hive, RUN_KEY, name))

    return keys, values


def scan_appx():
    """Пакеты Roblox, установленные из Microsoft Store."""
    code, output = run_hidden([
        "powershell", "-NoProfile", "-NonInteractive", "-Command",
        PS_UTF8 + "Get-AppxPackage *ROBLOX* | Select-Object -ExpandProperty PackageFullName",
    ])
    if code != 0:
        return []
    packages = []
    for line in output.splitlines():
        line = line.strip()
        if "roblox" in line.lower() and _PACKAGE_RE.match(line):
            packages.append(line)
    return packages


def collect_all(profile, local_appdata):
    """Всё, что связано с Roblox у текущего пользователя и в системе."""
    desktop = known_folder(CSIDL_DESKTOPDIRECTORY) or profile / "Desktop"
    targets = collect_profile(profile, local_appdata, desktop, with_system=True)

    known = {norm_key(p) for p in targets.folders}
    for folder in scan_system_folders():
        if norm_key(folder) not in known:
            targets.folders.append(folder)

    targets.reg_keys, targets.reg_values = scan_registry()
    targets.appx = scan_appx()
    return targets


# ---------------------------------------------------------------------------
# Удаление
# ---------------------------------------------------------------------------

def kill_roblox_processes():
    """Останавливает процессы Roblox — иначе их файлы не удалить."""
    self_path = os.path.abspath(sys.executable).replace("'", "''")
    command = (
        PS_UTF8
        + "Get-Process -ErrorAction SilentlyContinue | Where-Object { "
        + f"$_.Id -ne {os.getpid()} -and $_.Path -ne '{self_path}' -and ("
        + "$_.Path -like '*\\Roblox\\*' -or $_.Path -like '*\\Roblox' "
        + "-or $_.Path -like '*ROBLOXCORPORATION.ROBLOX*') "
        + "} | Stop-Process -Force -ErrorAction SilentlyContinue"
    )
    run_hidden(["powershell", "-NoProfile", "-NonInteractive", "-Command", command])
    for name in ROBLOX_PROCESSES:
        run_hidden(["taskkill", "/F", "/T", "/IM", name], timeout=30)
    time.sleep(1.5)


def _remove_tree(path):
    """Удаляет папку со всем содержимым, снимая атрибут «только для чтения»."""
    def handler(func, target, _error):
        try:
            os.chmod(target, stat.S_IWRITE)
            func(target)
        except Exception:
            pass

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=handler)
    else:
        shutil.rmtree(path, onerror=handler)


def delete_path(path):
    """Удаляет файл или папку. Если не получилось — бросает исключение."""
    if not is_safe_to_delete(path):
        raise RuntimeError("путь не похож на Roblox — пропущен для безопасности")

    last_error = "объект всё ещё существует"
    for _attempt in range(4):
        try:
            if path.is_symlink() or path.is_file():
                path.unlink()
            elif path.is_dir():
                _remove_tree(path)
            if not path.exists():
                return
        except Exception as exc:
            last_error = exc
        time.sleep(1.0)
    raise RuntimeError(last_error)


def delete_reg_tree(hive, subkey):
    """Удаляет ключ реестра вместе со всеми вложенными ключами."""
    try:
        with winreg.OpenKey(hive, subkey, 0, winreg.KEY_ALL_ACCESS) as key:
            while True:
                try:
                    child = winreg.EnumKey(key, 0)
                except OSError:
                    break
                delete_reg_tree(hive, subkey + "\\" + child)
    except FileNotFoundError:
        return
    winreg.DeleteKey(hive, subkey)


def delete_reg_value(hive, subkey, name):
    with winreg.OpenKey(hive, subkey, 0, winreg.KEY_SET_VALUE) as key:
        winreg.DeleteValue(key, name)


def remove_appx(package):
    code, _output = run_hidden([
        "powershell", "-NoProfile", "-NonInteractive", "-Command",
        PS_UTF8 + f"Remove-AppxPackage -Package '{package}' -ErrorAction Stop",
    ])
    return code == 0


def hive_name(hive):
    return {winreg.HKEY_CURRENT_USER: "HKCU", winreg.HKEY_LOCAL_MACHINE: "HKLM"}.get(hive, str(hive))


def print_targets(title, targets):
    log(title)
    if targets.folders:
        log("  Папки:")
        for path in targets.folders:
            log(f"    [папка]  {path}")
    if targets.shortcuts:
        log("  Ярлыки:")
        for path in targets.shortcuts:
            log(f"    [ярлык]  {path}")
    if targets.reg_keys:
        log("  Ключи реестра:")
        for hive, subkey in targets.reg_keys:
            log(f"    [реестр] {hive_name(hive)}\\{subkey}")
    if targets.reg_values:
        log("  Параметры реестра:")
        for hive, subkey, name in targets.reg_values:
            log(f"    [реестр] {hive_name(hive)}\\{subkey}\\{name}")
    if targets.appx:
        log("  Пакеты Microsoft Store:")
        for package in targets.appx:
            log(f"    [store]  {package}")
    log()


def delete_targets(targets):
    """Удаляет всё найденное. Возвращает (количество удалённого, список ошибок)."""
    removed, errors = 0, []

    # Сначала пакет Microsoft Store — он сам убирает свои файлы и процессы.
    for package in targets.appx:
        try:
            if not remove_appx(package):
                raise RuntimeError("PowerShell вернул ошибку")
            log(f"  Удалён пакет Microsoft Store: {package}")
            removed += 1
        except Exception as exc:
            errors.append(f"{package}: {exc}")
            log(f"  НЕ УДАЛОСЬ: {package}  ({exc})")

    for path in targets.folders + targets.shortcuts:
        try:
            delete_path(path)
            log(f"  Удалено: {path}")
            removed += 1
        except Exception as exc:
            errors.append(f"{path}: {exc}")
            log(f"  НЕ УДАЛОСЬ: {path}  ({exc})")

    for hive, subkey in targets.reg_keys:
        try:
            delete_reg_tree(hive, subkey)
            log(f"  Удалён ключ реестра: {hive_name(hive)}\\{subkey}")
            removed += 1
        except Exception as exc:
            errors.append(f"{hive_name(hive)}\\{subkey}: {exc}")
            log(f"  НЕ УДАЛОСЬ: {hive_name(hive)}\\{subkey}  ({exc})")

    for hive, subkey, name in targets.reg_values:
        try:
            delete_reg_value(hive, subkey, name)
            log(f"  Удалён параметр реестра: {hive_name(hive)}\\{subkey}\\{name}")
            removed += 1
        except Exception as exc:
            errors.append(f"{hive_name(hive)}\\{subkey}\\{name}: {exc}")
            log(f"  НЕ УДАЛОСЬ: {hive_name(hive)}\\{subkey}\\{name}  ({exc})")

    return removed, errors


# ---------------------------------------------------------------------------
# Основная программа
# ---------------------------------------------------------------------------

def main():
    setup_console()
    dry_run = "--dry-run" in sys.argv[1:]

    log("=" * 64)
    log("  ПОЛНОЕ УДАЛЕНИЕ ROBLOX С КОМПЬЮТЕРА")
    log("=" * 64)

    user, profile, local_appdata = detect_user()
    log(f"Текущий пользователь : {user}")
    log(f"Папка профиля        : {profile}")
    log(f"Путь к Roblox        : {local_appdata / 'Roblox'}")
    log()

    targets = collect_all(profile, local_appdata)
    others = find_other_profiles(profile)
    other_targets = Targets()
    for other in others:
        other_targets.merge(collect_profile(
            other, other / "AppData" / "Local", other / "Desktop", with_system=False))

    if targets:
        print_targets("Найдены следующие объекты Roblox:", targets)
    else:
        log("У текущего пользователя Roblox не найден.")
        log()

    if other_targets:
        print_targets("Также Roblox найден у других пользователей:", other_targets)

    if not targets and not other_targets:
        log("Roblox на компьютере не найден. Удалять нечего.")
        pause()
        return

    if dry_run:
        log("Режим проверки (--dry-run): ничего не удалено.")
        pause()
        return

    include_current = bool(targets)
    include_others = False

    if targets and not confirm("Введите YES и нажмите Enter, чтобы удалить всё перечисленное."):
        log("Удаление отменено.")
        pause()
        return

    if other_targets:
        if confirm("Удалить Roblox также у других пользователей? (YES — да, Enter — нет)"):
            targets.merge(other_targets)
            include_others = True
        else:
            log("Roblox у других пользователей оставлен.")

    if not targets:
        log("Ничего не выбрано для удаления.")
        pause()
        return

    log()
    log("Останавливаю процессы Roblox...")
    kill_roblox_processes()

    log("Удаляю...")
    removed, errors = delete_targets(targets)

    # Итоговая проверка: что осталось
    remaining = Targets()
    if include_current:
        remaining.merge(collect_all(profile, local_appdata))
    if include_others:
        for other in others:
            remaining.merge(collect_profile(
                other, other / "AppData" / "Local", other / "Desktop", with_system=False))

    log()
    log("=" * 64)
    log(f"Удалено объектов: {removed}")
    if remaining:
        print_targets("НЕ ВСЁ УДАЛОСЬ. Осталось:", remaining)
    else:
        log("ГОТОВО. Roblox полностью удалён с компьютера.")
    if errors and not is_admin():
        log("Совет: запустите программу от имени администратора")
        log("(правый клик по файлу → «Запуск от имени администратора»).")
    log("=" * 64)
    pause()


if __name__ == "__main__":
    main()
