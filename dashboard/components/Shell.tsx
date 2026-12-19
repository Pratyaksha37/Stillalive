"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { type ReactNode, useEffect, useState } from "react";
import { getToken, post, setToken } from "@/lib/api";

export default function Shell({ children }: { children: ReactNode }) {
  const router = useRouter();
  const [ready, setReady] = useState(false);

  useEffect(() => {
    if (!getToken()) router.replace("/login");
    else setReady(true);
  }, [router]);

  async function logout() {
    try {
      await post("/auth/logout");
    } finally {
      setToken(null);
      router.replace("/login");
    }
  }

  if (!ready) return null;
  return (
    <>
      <nav className="nav">
        <Link href="/" className="brand">
          Stillalive
        </Link>
        <Link href="/">Projects</Link>
        <Link href="/budget">Budget</Link>
        <Link href="/connections">Connections</Link>
        <Link href="/events">Event log</Link>
        <Link href="/settings">Settings</Link>
        <button onClick={logout}>Log out</button>
      </nav>
      <main className="shell">{children}</main>
    </>
  );
}
