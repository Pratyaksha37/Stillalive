from datetime import timedelta

from stillalive.models import ResourceStateValue as S
from stillalive.policy.engine import Snapshot, assess
from stillalive.rules import get_rule, load_rules

from .conftest import NOW


def test_rules_load_and_carry_sources():
    rules = load_rules()
    assert ("qdrant", "vector_db") in rules
    for rule in rules.values():
        assert rule.source_url.startswith("https://")
        assert rule.version >= 1


def test_supabase_keep_safe_is_scheduled_with_margin():
    rule = get_rule("supabase", "postgres")
    last = NOW - timedelta(days=1)
    a = assess(
        rule, Snapshot(observed=S.active, created_at=NOW - timedelta(days=60), last_activity_at=last), NOW
    )
    assert a.state is S.active
    assert a.next_risk == "suspension"
    assert a.next_risk_at == last + timedelta(days=7)
    assert a.keep_safe_due_at == last + timedelta(days=3)
    assert a.alerts == []


def test_unknown_activity_runs_keep_safe_now():
    rule = get_rule("qdrant", "vector_db")
    a = assess(rule, Snapshot(observed=S.active, created_at=NOW - timedelta(days=2)), NOW)
    assert a.keep_safe_due_at == NOW


def test_no_alert_while_keep_safe_is_on_schedule():
    rule = get_rule("qdrant", "vector_db")
    snap = Snapshot(
        observed=S.active, created_at=NOW - timedelta(days=30), last_activity_at=NOW - timedelta(days=3)
    )
    assert assess(rule, snap, NOW).alerts == []


def test_alerts_when_keep_safe_falls_behind():
    rule = get_rule("qdrant", "vector_db")
    snap = Snapshot(
        observed=S.active, created_at=NOW - timedelta(days=30), last_activity_at=NOW - timedelta(days=5)
    )
    a = assess(rule, snap, NOW)
    # 2 days left: inside the 7d and 72h thresholds, not yet 24h.
    assert a.alerts == ["7d", "72h"]


def test_paused_actions_alert_on_the_plain_thresholds():
    rule = get_rule("supabase", "postgres")
    snap = Snapshot(
        observed=S.active,
        created_at=NOW - timedelta(days=30),
        last_activity_at=NOW - timedelta(days=1),
        actions_enabled=False,
    )
    assert assess(rule, snap, NOW).alerts == ["7d"]


def test_suspended_qdrant_counts_down_to_deletion():
    rule = get_rule("qdrant", "vector_db")
    since = NOW - timedelta(days=20)
    a = assess(
        rule, Snapshot(observed=S.suspended, created_at=NOW - timedelta(days=60), state_since=since), NOW
    )
    assert a.next_risk == "deletion"
    assert a.next_risk_at == since + timedelta(days=21)
    assert a.alerts == ["7d", "72h", "24h"]


def test_suspended_supabase_has_restore_window():
    rule = get_rule("supabase", "postgres")
    a = assess(rule, Snapshot(observed=S.suspended, created_at=NOW, state_since=NOW), NOW)
    assert a.next_risk == "restore_window_closes"
    assert a.next_risk_at == NOW + timedelta(days=90)


def test_render_postgres_expiry():
    rule = get_rule("render", "postgres")
    created = NOW - timedelta(days=25)
    a = assess(rule, Snapshot(observed=S.active, created_at=created), NOW)
    assert a.state is S.expiring
    assert a.next_risk == "expiry"
    assert a.next_risk_at == created + timedelta(days=30)
    assert a.alerts == ["7d"]


def test_render_postgres_prefers_platform_expiry_date():
    rule = get_rule("render", "postgres")
    expires = NOW + timedelta(hours=20)
    a = assess(rule, Snapshot(observed=S.active, created_at=NOW - timedelta(days=1), expires_at=expires), NOW)
    assert a.next_risk_at == expires
    assert a.alerts == ["7d", "72h", "24h"]


def test_render_web_service_sleeps_after_idle():
    rule = get_rule("render", "web_service")
    awake = assess(
        rule, Snapshot(observed=S.active, created_at=NOW, last_activity_at=NOW - timedelta(minutes=5)), NOW
    )
    assert awake.state is S.active and awake.next_risk == "sleep"
    asleep = assess(
        rule, Snapshot(observed=S.active, created_at=NOW, last_activity_at=NOW - timedelta(minutes=30)), NOW
    )
    assert asleep.state is S.sleeping
    assert asleep.alerts == []


def test_deleted_is_terminal():
    rule = get_rule("qdrant", "vector_db")
    a = assess(rule, Snapshot(observed=S.deleted, created_at=NOW), NOW)
    assert a.state is S.deleted and a.next_risk is None
