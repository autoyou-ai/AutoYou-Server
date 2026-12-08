"""Default agent availability and access, with isolated configuration."""
import pytest

import server
from autoyou_agents.shared_tools import scheduler_mission_control as security


EVERYDAY_WEBSITES = (
    "ads_watching_agent", "music_agent", "backup_agent", "donation_agent",
    "earnings_agent", "games_agent", "notes_agent", "reminders_agent", "page_agent",
    "profile_agent", "remote_desktop_agent", "tasks_agent", "media_agent",
)


def _security_runtime(monkeypatch, *, require_otp):
    cfg = server._default_config()
    cfg["agent_websites"] = {"require_otp": require_otp}
    monkeypatch.setattr(server.STATE, "config", cfg)
    monkeypatch.setattr(security, "_runtime_server", lambda: server)
    monkeypatch.setattr(security, "_totp_capabilities", lambda: {"totp_configured": True})
    monkeypatch.setattr(server, "agent_has_assigned_2fa_profile", lambda _: False)
    return cfg


def test_prompt_history_website_follows_the_global_switch(monkeypatch):
    # Since 2026-11-27 every agent website, My Prompt included, is open by
    # default and the owner's "require the authenticator code on all agent
    # websites" switch gates them all. An admin choice for this agent wins.
    cfg = _security_runtime(monkeypatch, require_otp=False)
    assert security._get_agent_security_settings("prompts_agent")["auth_mode"] == "open"
    cfg["agent_websites"]["require_otp"] = True
    settings = security._get_agent_security_settings("prompts_agent")
    assert settings["auth_mode"] == "totp"
    assert settings["bypass_global_otp"] is False
    cfg.setdefault("agent_ui_security", {})["prompts_agent"] = {"auth_mode": "open"}
    assert security._get_agent_security_settings("prompts_agent")["auth_mode"] == "open"


@pytest.mark.parametrize("agent_name", EVERYDAY_WEBSITES)
def test_everyday_websites_follow_the_global_switch_and_admin_choices(agent_name, monkeypatch):
    cfg = _security_runtime(monkeypatch, require_otp=False)
    assert security._get_agent_security_settings(agent_name)["auth_mode"] == "open"

    # The global switch now gates everyday websites too (no per-agent bypass).
    cfg["agent_websites"]["require_otp"] = True
    assert security._get_agent_security_settings(agent_name)["auth_mode"] == "totp"

    # An explicit admin choice for this agent wins in either direction.
    cfg.setdefault("agent_ui_security", {})[agent_name] = {"auth_mode": "open"}
    assert security._get_agent_security_settings(agent_name)["auth_mode"] == "open"
    cfg["agent_ui_security"][agent_name] = {"auth_mode": "totp"}
    cfg["agent_websites"]["require_otp"] = False
    assert security._get_agent_security_settings(agent_name)["auth_mode"] == "totp"
    del cfg["agent_ui_security"][agent_name]
    assert security._get_agent_security_settings(agent_name)["auth_mode"] == "open"

    # An assigned 2FA profile asks for its code unless the admin opened the site.
    monkeypatch.setattr(server, "agent_has_assigned_2fa_profile", lambda _: True)
    assigned = security._get_agent_security_settings(agent_name)
    assert assigned["auth_mode"] == "totp" and assigned["per_agent_profile"] is True
    cfg["agent_ui_security"][agent_name] = {"auth_mode": "open"}
    assert security._get_agent_security_settings(agent_name)["auth_mode"] == "open"


def test_new_servers_default_to_editor_and_preserve_saved_roles():
    assert server._default_config()["autoyou_page"]["remote_access_role"] == "editor"
    fresh = {}
    server._apply_default_autoyou_page_config(fresh)
    assert fresh["autoyou_page"]["remote_access_role"] == "editor"
    assert server._get_remote_browser_access_role({}) == "editor"
    assert server._admin_permissions_snapshot({})["remote_access_role"] == "editor"
    for role in ("viewer", "editor", "admin"):
        cfg = {"autoyou_page": {"remote_access_role": role}}
        server._apply_default_autoyou_page_config(cfg)
        assert server._get_remote_browser_access_role(cfg) == role
    # Invalid role claims still fail closed; changing a preference default
    # must not grant permissions to a missing or malformed identity header.
    assert server.normalize_remote_access_role(None) == "viewer"
    assert server._get_remote_browser_access_role({"autoyou_page": {"remote_access_role": "invalid"}}) == "viewer"


def test_game_website_enabled_by_default_and_preserves_an_explicit_disable():
    assert server._get_agent_frontend_enabled("games_agent", cfg={}) is True
    assert server._get_agent_frontend_enabled("games_agent", cfg={"agent_frontends": {"games_agent": {"enabled": False}}}) is False
    assert server._get_agent_frontend_enabled("admin_agent", cfg={}) is False
