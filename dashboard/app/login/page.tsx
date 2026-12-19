"use client";

import { useRouter } from "next/navigation";
import { type FormEvent, useState } from "react";
import { ApiError, post, setToken } from "@/lib/api";

export default function LoginPage() {
  const router = useRouter();
  const [mode, setMode] = useState<"login" | "signup">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [totp, setTotp] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const body =
        mode === "login"
          ? { email, password, totp: totp || undefined }
          : { email, password, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone };
      const { token } = await post<{ token: string }>(`/auth/${mode}`, body);
      setToken(token);
      router.replace("/");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not reach the server");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="auth-box panel">
      <h1>{mode === "login" ? "Log in" : "Create account"}</h1>
      <p className="muted">Protect free-tier projects from suspension, deletion and expiry.</p>
      <form onSubmit={submit}>
        <label htmlFor="email">Email</label>
        <input id="email" type="email" value={email} onChange={(e) => setEmail(e.target.value)} required />
        <label htmlFor="password">Password</label>
        <input
          id="password"
          type="password"
          minLength={mode === "signup" ? 10 : undefined}
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          required
        />
        {mode === "login" && (
          <>
            <label htmlFor="totp">Two-factor code (if enabled)</label>
            <input id="totp" inputMode="numeric" value={totp} onChange={(e) => setTotp(e.target.value)} />
          </>
        )}
        {error && <p className="error">{error}</p>}
        <div className="row" style={{ marginTop: 16 }}>
          <button className="primary" disabled={busy}>
            {mode === "login" ? "Log in" : "Sign up"}
          </button>
          <button type="button" onClick={() => setMode(mode === "login" ? "signup" : "login")}>
            {mode === "login" ? "Create an account" : "I have an account"}
          </button>
        </div>
      </form>
    </div>
  );
}
