# -*- coding: utf-8 -*-
"""本地 JSON 持久化：账号、全局发件人名单、已处理 UID、设置。"""
from __future__ import annotations

import copy
import json
import os
import threading
import uuid
from datetime import datetime

from . import config

ACCOUNTS_FILE = "accounts.json"
RULES_FILE = "lists.json"
UIDS_FILE = "processed_uids.json"
SETTINGS_FILE = "settings.json"


def _atomic_write(path: str, data) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _read_json(path: str, default):
    if not os.path.exists(path):
        return copy.deepcopy(default)
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return copy.deepcopy(default)


class Storage:
    def __init__(self, directory: str | None = None):
        self.dir = directory or config.data_dir()
        os.makedirs(self.dir, exist_ok=True)
        self._lock = threading.RLock()
        self.accounts = _read_json(os.path.join(self.dir, ACCOUNTS_FILE), {"accounts": []})
        self.rules = _read_json(os.path.join(self.dir, RULES_FILE), {"rules": {}})
        self.uids = _read_json(os.path.join(self.dir, UIDS_FILE), {"processed": {}})
        self.settings = _read_json(os.path.join(self.dir, SETTINGS_FILE), copy.deepcopy(config.DEFAULT_SETTINGS))
        for k, v in config.DEFAULT_SETTINGS.items():
            self.settings.setdefault(k, v)
        # 旧版本默认每文件夹只加载 300 封（两个账号就永远是 600），虚拟列表已支持大列表，升级到 500
        if not self.settings.get("cap_v2"):
            if int(self.settings.get("max_fetch_per_folder", 300)) == 300:
                self.settings["max_fetch_per_folder"] = 500
            self.settings["cap_v2"] = True
            _atomic_write(os.path.join(self.dir, SETTINGS_FILE), self.settings)
        if "accounts" not in self.accounts or not isinstance(self.accounts["accounts"], list):
            self.accounts = {"accounts": []}
        if "rules" not in self.rules or not isinstance(self.rules["rules"], dict):
            self.rules = {"rules": {}}
        if "processed" not in self.uids or not isinstance(self.uids["processed"], dict):
            self.uids = {"processed": {}}

    # ---------- 账号 ----------
    def get_accounts(self) -> list[dict]:
        with self._lock:
            return copy.deepcopy(self.accounts["accounts"])

    def get_account(self, account_id: str) -> dict | None:
        with self._lock:
            for a in self.accounts["accounts"]:
                if a.get("id") == account_id:
                    return copy.deepcopy(a)
        return None

    def add_account(self, data: dict) -> dict:
        provider = data.get("provider", "QQ")
        preset = config.PROVIDERS.get(provider, config.PROVIDERS["QQ"])
        with self._lock:
            same_type = [a for a in self.accounts["accounts"] if a.get("provider") == provider]
            alias = (data.get("alias") or "").strip()
            if not alias:
                alias = f"{preset['tag']}-账号{len(same_type) + 1}"
            acc = {
                "id": "acc_" + uuid.uuid4().hex[:12],
                "provider": provider,
                "alias": alias,
                "host": (data.get("host") or preset["host"]).strip(),
                "port": int(data.get("port") or preset["port"]),
                "use_ssl": bool(data.get("use_ssl", preset["ssl"])),
                "username": (data.get("username") or "").strip(),
                "auth_code": (data.get("auth_code") or "").strip(),
                "enabled": bool(data.get("enabled", True)),
                "created_at": datetime.now().isoformat(timespec="seconds"),
            }
            self.accounts["accounts"].append(acc)
            _atomic_write(os.path.join(self.dir, ACCOUNTS_FILE), self.accounts)
            return copy.deepcopy(acc)

    def update_account(self, account_id: str, data: dict) -> dict | None:
        with self._lock:
            for acc in self.accounts["accounts"]:
                if acc.get("id") == account_id:
                    for k in ("provider", "alias", "host", "port", "use_ssl", "username", "auth_code", "enabled"):
                        if k in data:
                            acc[k] = data[k]
                    _atomic_write(os.path.join(self.dir, ACCOUNTS_FILE), self.accounts)
                    return copy.deepcopy(acc)
        return None

    def delete_account(self, account_id: str) -> None:
        with self._lock:
            self.accounts["accounts"] = [a for a in self.accounts["accounts"] if a.get("id") != account_id]
            _atomic_write(os.path.join(self.dir, ACCOUNTS_FILE), self.accounts)
            self.uids["processed"].pop(account_id, None)
            _atomic_write(os.path.join(self.dir, UIDS_FILE), self.uids)

    # ---------- 全局发件人名单 ----------
    def get_rules(self) -> dict[str, str]:
        with self._lock:
            return dict(self.rules["rules"])

    def get_rule(self, sender: str) -> str | None:
        with self._lock:
            return self.rules["rules"].get((sender or "").strip().lower())

    def set_rule(self, sender: str, category: str) -> str | None:
        """覆盖发件人分类，返回旧分类。"""
        key = (sender or "").strip().lower()
        with self._lock:
            old = self.rules["rules"].get(key)
            if category is None:
                self.rules["rules"].pop(key, None)
            else:
                self.rules["rules"][key] = category
            _atomic_write(os.path.join(self.dir, RULES_FILE), self.rules)
            return old

    def remove_rule(self, sender: str) -> bool:
        key = (sender or "").strip().lower()
        with self._lock:
            if key in self.rules["rules"]:
                del self.rules["rules"][key]
                _atomic_write(os.path.join(self.dir, RULES_FILE), self.rules)
                return True
        return False

    def export_lists(self) -> dict:
        with self._lock:
            grouped = {c: [] for c in config.CATEGORIES}
            for sender, cat in sorted(self.rules["rules"].items()):
                if cat in grouped:
                    grouped[cat].append(sender)
            return {
                "app": config.APP_NAME,
                "version": 1,
                "exported_at": datetime.now().isoformat(timespec="seconds"),
                "lists": grouped,
            }

    def import_lists(self, payload: dict, mode: str = "merge") -> int:
        """导入备份。mode=merge 覆盖同名发件人并保留其余；mode=replace 全量替换。"""
        rules_in: dict[str, str] = {}
        if isinstance(payload, dict) and isinstance(payload.get("lists"), dict):
            for cat, senders in payload["lists"].items():
                if cat in config.CATEGORIES and isinstance(senders, list):
                    for s in senders:
                        if isinstance(s, str) and s.strip():
                            rules_in[s.strip().lower()] = cat
        elif isinstance(payload, dict) and isinstance(payload.get("rules"), dict):
            for s, cat in payload["rules"].items():
                if isinstance(s, str) and cat in config.CATEGORIES:
                    rules_in[s.strip().lower()] = cat
        else:
            raise ValueError("备份文件格式不正确")
        with self._lock:
            if mode == "replace":
                self.rules["rules"] = rules_in
            else:
                self.rules["rules"].update(rules_in)
            _atomic_write(os.path.join(self.dir, RULES_FILE), self.rules)
        return len(rules_in)

    # ---------- 已处理 UID ----------
    def is_uid_processed(self, account_id: str, folder: str, uid: str) -> bool:
        with self._lock:
            return str(uid) in self.uids["processed"].get(account_id, {}).get(folder, [])

    def mark_uid_processed(self, account_id: str, folder: str, uid: str) -> None:
        with self._lock:
            acc = self.uids["processed"].setdefault(account_id, {})
            lst = acc.setdefault(folder, [])
            u = str(uid)
            if u not in lst:
                lst.append(u)
                cap = config.MAX_PROCESSED_UIDS_PER_FOLDER
                if len(lst) > cap:
                    acc[folder] = lst[-cap:]
            _atomic_write(os.path.join(self.dir, UIDS_FILE), self.uids)

    def unmark_uid_processed(self, account_id: str, folder: str, uid: str) -> None:
        with self._lock:
            acc = self.uids["processed"].get(account_id)
            if acc and folder in acc:
                acc[folder] = [u for u in acc[folder] if str(u) != str(uid)]
                _atomic_write(os.path.join(self.dir, UIDS_FILE), self.uids)

    def get_processed_uids(self, account_id: str, folder: str) -> set[str]:
        with self._lock:
            return set(self.uids["processed"].get(account_id, {}).get(folder, []))

    # ---------- 设置 ----------
    def get_settings(self) -> dict:
        with self._lock:
            return dict(self.settings)

    def set_setting(self, key: str, value) -> None:
        with self._lock:
            self.settings[key] = value
            _atomic_write(os.path.join(self.dir, SETTINGS_FILE), self.settings)
