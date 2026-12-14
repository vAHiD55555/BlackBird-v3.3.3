#!/usr/bin/env python3
"""ساخت، فهرست و حذف کاربر محلی برای ورود با نام کاربری و رمز.

نمونه:
  python3 scripts/add_user.py boss --role admin
  python3 scripts/add_user.py boss --role user --name "Boss"
  python3 scripts/add_user.py --list
  python3 scripts/add_user.py boss --delete

رمز با --password داده می‌شود؛ اگر ندهید، پنهان پرسیده می‌شود.
رمزها فقط به‌صورت PBKDF2 ذخیره می‌شوند (فایل var/users.json).
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from blackbird.security import local_users  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="مدیریت کاربران محلی BlackBird")
    parser.add_argument("username", nargs="?", help="نام کاربری")
    parser.add_argument("--role", default="user", choices=list(local_users.ROLES))
    parser.add_argument("--name", default="")
    parser.add_argument("--password", default="")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--delete", action="store_true")
    args = parser.parse_args()

    path = local_users.users_path()
    if args.list:
        users = local_users.load_users()
        if not users:
            print(f"هیچ کاربری نیست ({path})")
            return 0
        for user in users:
            print(f"{user.get('username')}  role={user.get('role')}  name={user.get('name')}")
        return 0

    if not args.username:
        parser.error("نام کاربری لازم است")

    if args.delete:
        if local_users.remove_user(args.username):
            print(f"کاربر حذف شد: {args.username}")
            return 0
        print("کاربر پیدا نشد")
        return 1

    password = args.password or getpass.getpass("رمز: ")
    if not args.password:
        again = getpass.getpass("تکرار رمز: ")
        if password != again:
            print("رمزها یکسان نیستند")
            return 1
    try:
        record = local_users.add_user(args.username, password, args.role, args.name)
    except ValueError as exc:
        print(f"خطا: {exc}")
        return 1
    print(f"کاربر ساخته شد: {record['username']} ({record['role']}) → {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
