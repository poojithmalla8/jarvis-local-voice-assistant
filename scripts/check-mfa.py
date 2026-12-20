#!/usr/bin/env python3
"""Print whether TOTP is available for the owner. Never prints secrets."""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "cfg", Path.home() / "src/voice-assistant/scripts/configure-ha.py"
)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
user, password = mod.load_creds()
token = mod.login(user, password)
del password
ws = mod.HassWS(mod.BASE, token)
try:
    res = ws.call({"type": "auth/current_user"})
finally:
    ws.close()
name = res.get("name")
is_owner = res.get("is_owner")
modules = res.get("mfa_modules") or []
safe = [{"id": m.get("id"), "name": m.get("name"), "enabled": m.get("enabled")} for m in modules]
print(f"user={name} is_owner={is_owner}")
print(f"mfa_modules={safe}")
totp = next((m for m in modules if m.get("id") == "totp"), None)
if totp:
    enrolled = bool(totp.get("enabled"))
    print(f"totp_available=yes totp_enrolled={enrolled}")
else:
    print("totp_available=no totp_enrolled=no")
