"use client";

import { useRouter } from "next/navigation";
import { type FormEvent, useEffect, useState } from "react";
import Shell from "@/components/Shell";
import { ApiError, api, del, patch, post, setToken } from "@/lib/api";

interface Me {
  email: string;
  timezone: string;
  alert_channels: { email?: string; telegram_chat_id?: string };
  actions_paused: boolean;
  totp_enabled: boolean;
}

export default function SettingsPage() {
  return (
    <Shell>
      <Settings />
    </Shell>
  );
}

function Settings() {
  const router = useRouter();
  const [me, setMe] = useState<Me | null>(null);
  const [saved, setSaved] = useState(false);
  const [totp, setTotp] = useState<{ secret: string; otpauth_uri: string } | null>(null);
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api<Me>("/auth/me").then(setMe);
  }, []);

  if (!me) return <p className="muted">Loading…</p>;

  async function save(e: FormEvent) {
    e.preventDefault();
    setMe(await patch<Me>("/auth/me", { timezone: me!.timezone, alert_channels: me!.alert_channels }));
    setSaved(true);
  }

  async function togglePause() {
    setMe(await patch<Me>("/auth/me", { actions_paused: !me!.actions_paused }));
  }

  async function enableTotp() {
    try {
      setMe(await post<Me>("/auth/totp/enable", { secret: totp!.secret, code }));
      setTotp(null);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed");
    }
  }

  async function deleteAccount() {
    if (!confirm("Delete your account, all stored credentials and all history? This cannot be undone."))
      return;
    await del("/auth/me");
    setToken(null);
    router.replace("/login");
  }

  return (
    <>
      <h1>Settings</h1>
      <form className="panel" onSubmit={save}>
        <h2 style={{ marginTop: 0 }}>Alerts</h2>
        <p className="muted">Sent 7 days, 72 hours and 24 hours before a suspension, deletion or expiry.</p>
        <label>Email</label>
        <input
          type="email"
          value={me.alert_channels.email ?? ""}
          onChange={(e) => setMe({ ...me, alert_channels: { ...me.alert_channels, email: e.target.value } })}
        />
        <label>Telegram chat ID</label>
        <input
          value={me.alert_channels.telegram_chat_id ?? ""}
          placeholder="Message the bot, then paste your chat ID"
          onChange={(e) =>
            setMe({ ...me, alert_channels: { ...me.alert_channels, telegram_chat_id: e.target.value } })
          }
        />
        <label>Time zone</label>
        <input value={me.timezone} onChange={(e) => setMe({ ...me, timezone: e.target.value })} />
        <p className="row">
          <button className="primary">Save</button>
          {saved && <span className="muted">Saved.</span>}
        </p>
      </form>

      <div className="panel" style={{ marginTop: 16 }}>
        <h2 style={{ marginTop: 0 }}>Automation</h2>
        <p className="muted">
          {me.actions_paused
            ? "All automated actions are paused. Observation and alerts continue."
            : "Automated keep-safe actions are running."}
        </p>
        <button onClick={togglePause}>{me.actions_paused ? "Resume everything" : "Pause everything"}</button>
      </div>

      <div className="panel" style={{ marginTop: 16 }}>
        <h2 style={{ marginTop: 0 }}>Two-factor sign-in</h2>
        {me.totp_enabled ? (
          <p>Enabled.</p>
        ) : totp ? (
          <>
            <p>
              Add this secret to an authenticator app: <code>{totp.secret}</code>
            </p>
            <label>Code from the app</label>
            <div className="row">
              <input value={code} onChange={(e) => setCode(e.target.value)} style={{ flex: 1 }} />
              <button className="primary" onClick={enableTotp}>
                Enable
              </button>
            </div>
          </>
        ) : (
          <button onClick={async () => setTotp(await post("/auth/totp/setup"))}>Set up</button>
        )}
        {error && <p className="error">{error}</p>}
      </div>

      <div className="panel" style={{ marginTop: 16 }}>
        <h2 style={{ marginTop: 0 }}>Delete account</h2>
        <p className="muted">Revokes and deletes every stored credential, project and event immediately.</p>
        <button onClick={deleteAccount}>Delete my account</button>
      </div>
    </>
  );
}
