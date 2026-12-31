# -*- coding: utf-8 -*-
"""Aggregated signal from the user's own Telegram groups/channels. Runs on this PC only.

    python telegram_private.py setup     one-time: venv, login, choose chats, schedule
    python telegram_private.py chats     choose chats again
    python telegram_private.py collect   compute the signal once (add --publish to push it)
    python telegram_private.py revoke    log out, remove the schedule and the stored access

Security rules:
  * The Telegram session is stored encrypted with Windows DPAPI, outside the repository.
  * Read only: never sends, joins, deletes or marks messages as read.
  * Private 1:1 chats cannot be selected.
  * Only numbers leave this PC: no message text, chat names, senders or links.
"""
import asyncio
import ctypes
import getpass
import json
import os
import re
import shutil
import subprocess
import sys
from ctypes import wintypes
from datetime import datetime, timedelta, timezone

PRIVATE = os.path.join(os.path.expanduser("~"), ".home-front-private")
VAULT = os.path.join(PRIVATE, "vault.bin")
APP = os.path.join(PRIVATE, "app")
VENV = os.path.join(PRIVATE, "venv")
LOG = os.path.join(PRIVATE, "last-run.log")
TASK = "home-front-telegram"
MIN_CHATS, MIN_MESSAGES, PER_CHAT_LIMIT = 3, 30, 300
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# ---------- DPAPI: only this Windows user on this PC can decrypt ----------
class Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]


def dpapi(data, protect):
    buf = ctypes.create_string_buffer(data, len(data))
    source = Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    result = Blob()
    func = ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
    if not func(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.windll.kernel32.LocalFree(result.data)


def save_vault(vault):
    with open(VAULT + ".tmp", "wb") as f:
        f.write(dpapi(json.dumps(vault).encode("utf-8"), True))
    os.replace(VAULT + ".tmp", VAULT)


def load_vault():
    with open(VAULT, "rb") as f:
        return json.loads(dpapi(f.read(), False).decode("utf-8"))


def client_for(vault):
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    return TelegramClient(StringSession(vault.get("session", "")), vault["api_id"], vault["api_hash"],
                          device_model="home-front-monitor (read only)", receive_updates=False)


# ---------- setup ----------
def lock_folder():
    os.makedirs(APP, exist_ok=True)
    user = "%s\\%s" % (os.environ.get("USERDOMAIN", "."), os.environ["USERNAME"])
    subprocess.run(["icacls", PRIVATE, "/inheritance:r", "/grant:r", user + ":(OI)(CI)F"],
                   check=True, stdout=subprocess.DEVNULL)


def bootstrap():
    """Creates the private venv and re-runs setup inside it, from a private copy of the code."""
    lock_folder()
    here = os.path.dirname(os.path.abspath(__file__))
    for name in ("telegram_private.py", "monitor.py"):
        # A private copy, so a later "git pull" can never change the code that holds the access
        if os.path.normcase(here) != os.path.normcase(APP):
            shutil.copy2(os.path.join(here, name), os.path.join(APP, name))
    python = os.path.join(VENV, "Scripts", "python.exe")
    if not os.path.exists(python):
        subprocess.run([sys.executable, "-m", "venv", VENV], check=True)
    print("Installing Telethon (Telegram library, from pypi.org)...")
    subprocess.run([python, "-m", "pip", "install", "--quiet", "telethon>=1.36,<2"], check=True)
    raise SystemExit(subprocess.run(
        [python, os.path.join(APP, "telegram_private.py"), "setup-inner", here]).returncode)


def parse_selection(text, count):
    picked = set()
    for part in re.split(r"[,\s]+", text.strip()):
        match = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        if match:
            first, last = int(match[1]), int(match[2] or match[1])
            picked.update(n for n in range(first, last + 1) if 1 <= n <= count)
    return sorted(picked)


async def choose_chats(client, vault):
    dialogs = [d async for d in client.iter_dialogs() if d.is_group or d.is_channel]
    for number, d in enumerate(dialogs, 1):
        handle = getattr(d.entity, "username", None)
        print("%3d. %s %s" % (number, d.name, "(@%s)" % handle if handle else ""))
    print("\nChoose the NEWS groups/channels only. Example: 1-4,7,12")
    picked = parse_selection(input("Numbers: "), len(dialogs))
    if len(picked) < MIN_CHATS:
        raise SystemExit("Choose at least %d chats, so no single chat can be identified." % MIN_CHATS)
    vault["chats"] = [dialogs[n - 1].id for n in picked]
    print("Selected %d chats." % len(picked))


async def login_and_choose(vault):
    client = client_for(vault)
    await client.start(phone=lambda: input("Phone number (+972...): "),
                       code_callback=lambda: getpass.getpass("Login code from Telegram (hidden): "),
                       password=lambda: getpass.getpass("Telegram 2-step password (hidden): "))
    vault["session"] = client.session.save()
    save_vault(vault)
    await choose_chats(client, vault)
    save_vault(vault)
    await client.disconnect()


def setup_inner(repo):
    print("\nGet api_id and api_hash at https://my.telegram.org > API development tools\n")
    vault = {"api_id": int(input("api_id: ").strip()),
             "api_hash": getpass.getpass("api_hash (hidden): ").strip(),
             "repo": repo, "publish": False}
    asyncio.run(login_and_choose(vault))
    print("\nOnly these numbers would be published to the public page:")
    signal = collect(publish=False)
    print(json.dumps(signal, ensure_ascii=False, indent=2))
    if input("\nPublish them automatically every 30 minutes? (y/n): ").strip().lower() != "y":
        print("Not scheduled. Run setup again when you want it.")
        return
    vault = load_vault()
    vault["publish"] = True
    save_vault(vault)
    runner = '"%s" "%s" collect --publish' % (os.path.join(VENV, "Scripts", "pythonw.exe"),
                                             os.path.join(APP, "telegram_private.py"))
    subprocess.run(["schtasks", "/Create", "/F", "/SC", "MINUTE", "/MO", "30",
                    "/TN", TASK, "/TR", runner], check=True)
    collect(publish=True)
    print("Done. It now runs in the background while you are signed in to Windows.")


# ---------- collect ----------
async def read_messages(vault):
    since = datetime.now(timezone.utc) - timedelta(hours=24)
    client = client_for(vault)
    await client.connect()
    texts = []  # memory only, never written to disk
    try:
        if not await client.is_user_authorized():
            raise SystemExit("Telegram access was revoked. Run setup again.")
        await client.get_dialogs()
        for number, chat in enumerate(vault["chats"]):
            async for message in client.iter_messages(chat, limit=PER_CHAT_LIMIT):
                if message.date < since:
                    break
                if message.message:
                    texts.append((number, message.message))
    finally:
        await client.disconnect()
    return texts


def summarize(texts):
    """Messages in, numbers out."""
    import monitor
    items, chats, seen = [], set(), set()
    for chat, text in texts:
        title = monitor.clean(text)[:260]
        key = re.sub(r"\W", "", title)[:60]
        item = {"title": title, "kind": "social", "source": ""}
        if key and key not in seen and monitor.classify(item):
            seen.add(key)
            chats.add(chat)
            items.append(item)
    signal = {"updated": datetime.now(monitor.IL).isoformat(timespec="minutes"), "window_hours": 24}
    if len(chats) < MIN_CHATS or len(items) < MIN_MESSAGES:
        signal["insufficient"] = True
        return signal
    indices = monitor.compute(items)[0]
    signal["indices"] = {name: round(value * 2) / 2 for name, value in indices.items()}
    total = len(items)
    signal["volume"] = "30-100" if total < 100 else "100-300" if total < 300 else "300+"
    return signal


def git(repo, *args):
    helper = ["-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential"]
    subprocess.run(["git", "-C", repo, *helper, *args], check=True, creationflags=NO_WINDOW,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)


def publish_signal(repo, signal):
    path = os.path.join(repo, "private_signal.json")
    try:
        with open(path, encoding="utf-8") as f:
            old = json.load(f)
        age = datetime.fromisoformat(signal["updated"]) - datetime.fromisoformat(old["updated"])
        same = all(old.get(k) == signal.get(k) for k in ("indices", "volume", "insufficient"))
        if same and age < timedelta(hours=3):
            return
    except (OSError, ValueError, KeyError):
        pass
    with open(path, "w", encoding="utf-8") as f:
        json.dump(signal, f)
    git(repo, "add", "private_signal.json")
    git(repo, "commit", "-m", "Update signal", "--", "private_signal.json")
    git(repo, "pull", "--rebase", "--autostash")
    git(repo, "push")


def collect(publish):
    vault = load_vault()
    signal = summarize(asyncio.run(read_messages(vault)))
    if publish and vault.get("publish"):
        publish_signal(vault["repo"], signal)
    return signal


def revoke():
    async def logout():
        client = client_for(load_vault())
        await client.connect()
        await client.log_out()

    subprocess.run(["schtasks", "/Delete", "/F", "/TN", TASK], stderr=subprocess.DEVNULL)
    try:
        asyncio.run(logout())
    except Exception as error:
        print("Could not log out (%s). Terminate it in Telegram > Settings > Devices." % type(error).__name__)
    if os.path.exists(VAULT):
        os.remove(VAULT)
    print("Schedule removed and stored access deleted.")


def main():
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "setup":
        bootstrap()
    inside = os.path.join(VENV, "Scripts")
    if command in ("chats", "collect", "revoke") and os.path.normcase(os.path.dirname(sys.executable)) != os.path.normcase(inside):
        raise SystemExit(subprocess.run([os.path.join(inside, "python.exe"),
                                         os.path.join(APP, "telegram_private.py"), *sys.argv[1:]]).returncode)
    if command == "setup-inner":
        setup_inner(sys.argv[2])
    elif command == "chats":
        vault = load_vault()

        async def again():
            async with client_for(vault) as client:
                await choose_chats(client, vault)

        asyncio.run(again())
        save_vault(vault)
    elif command == "collect":
        try:
            signal = collect("--publish" in sys.argv)
            outcome = "ok"
        except BaseException as error:  # log the error type only, never content
            outcome, signal = "failed: " + type(error).__name__, None
        with open(LOG, "w", encoding="utf-8") as f:
            f.write("%s %s\n" % (datetime.now().isoformat(timespec="seconds"), outcome))
        if sys.stdout:
            print(outcome, json.dumps(signal) if signal else "")
    elif command == "revoke":
        revoke()
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
