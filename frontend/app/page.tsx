"use client";

import { FormEvent, useCallback, useEffect, useRef, useState } from "react";

type User = {
  id: string;
  username: string;
  email?: string;
  displayName: string;
  emailVerified?: boolean;
  avatarUrl?: string;
  bio?: string;
  drinkPreferences?: string[];
};

type Drink = {
  id: string;
  name: string;
  brand?: string;
  category: string;
  region?: string;
  avgRating: number;
  ratingsCount: number;
  sponsored?: boolean;
  sponsorName?: string;
  friendsAvgRating?: number | null;
  friendsWhoRated?: { displayName: string; rating: number }[];
};

type FeedItem = {
  id: string;
  userId: string;
  displayName: string;
  username: string;
  avatarUrl?: string;
  hasAvatar?: boolean | number;
  drinkName: string;
  category: string;
  rating: number;
  note?: string;
  photoUrl?: string;
  hasPhoto?: boolean | number;
  createdAt: string;
  reactionCount: number;
  commentCount: number;
  likedByMe: boolean | number;
  visibility: "PUBLIC" | "FRIENDS" | "PRIVATE";
};

type Reaction = { emoji: string; displayName: string };
type Comment = { id: string; body: string; createdAt: string; displayName: string };
type NotificationItem = {
  id: string;
  type: "REACTION" | "COMMENT" | "FRIEND_REQUEST" | "FRIEND_ACCEPTED";
  checkInId?: string;
  createdAt: string;
  readAt?: string;
  actorDisplayName: string;
  actorUsername: string;
  drinkName?: string;
};

type Friend = { id: string; username: string; displayName: string };
type UserSearchResult = Friend & {
  avatarUrl?: string;
  hasAvatar?: boolean | number;
  bio?: string;
  relationship: "NONE" | "FRIEND" | "PENDING_SENT" | "PENDING_RECEIVED";
};
type PublicProfile = UserSearchResult & {
  drinkPreferences: string[];
  relationship: UserSearchResult["relationship"] | "SELF";
  stats: { checkInCount: number; avgRating: number };
  posts: FeedItem[];
};
type FeedResponse = {
  items: FeedItem[];
  hasMore: boolean;
  nextOffset: number;
};
type HomeBootstrap = {
  user: User;
  feed: FeedResponse;
  leaderboard: { displayName: string; checkInCount: number }[];
  notificationCount: number;
};
type Incoming = {
  friendship_id: string;
  username: string;
  display_name: string;
};

const DEFAULT_API = "/api";
const CATEGORY_LABELS: Record<string, string> = {
  BEER: "Õlu",
  WINE: "Vein",
  SPIRIT: "Kange",
  COCKTAIL: "Kokteil",
  OTHER: "Muu",
};

function Stars({ value, compact = false }: { value: number; compact?: boolean }) {
  return (
    <span className={`stars ${compact ? "compact" : ""}`} aria-label={`${value} punkti viiest`}>
      <strong>{Number(value).toFixed(1)}</strong>
      <span>★</span>
    </span>
  );
}

function Avatar({
  user,
  large = false,
}: {
  user: {
    id?: string;
    userId?: string;
    displayName: string;
    avatarUrl?: string;
    hasAvatar?: boolean | number;
  };
  large?: boolean;
}) {
  const avatarUserId = user.userId || user.id;
  const source = user.avatarUrl || (user.hasAvatar && avatarUserId
    ? `/api/users/${avatarUserId}/avatar`
    : "");
  return (
    <div className={large ? "profile-avatar" : "mini-avatar"}>
      {source
        ? <img src={source} alt={`${user.displayName} profiilipilt`} loading="lazy" decoding="async" />
        : user.displayName.slice(0, 1)}
    </div>
  );
}

function timeAgo(value: string) {
  // SQLite's CURRENT_TIMESTAMP is UTC but omits the timezone suffix.
  // Mark those values as UTC so every browser can use its own local timezone.
  const hasTimezone = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(value);
  const normalized = hasTimezone ? value : `${value.replace(" ", "T")}Z`;
  const seconds = Math.max(1, Math.floor((Date.now() - new Date(normalized).getTime()) / 1000));
  if (seconds < 60) return "praegu";
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min tagasi`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h tagasi`;
  return `${Math.floor(seconds / 86400)} p tagasi`;
}

function urlBase64ToArrayBuffer(value: string): ArrayBuffer {
  const padding = "=".repeat((4 - (value.length % 4)) % 4);
  const raw = atob((value + padding).replace(/-/g, "+").replace(/_/g, "/"));
  const buffer = new ArrayBuffer(raw.length);
  const bytes = new Uint8Array(buffer);
  for (let index = 0; index < raw.length; index += 1) bytes[index] = raw.charCodeAt(index);
  return buffer;
}

export default function Home() {
  const apiBase = DEFAULT_API;
  const [user, setUser] = useState<User | null>(null);
  const [sessionChecked, setSessionChecked] = useState(false);
  const [tab, setTab] = useState("feed");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [installPrompt, setInstallPrompt] = useState<Event | null>(null);
  const [notificationCount, setNotificationCount] = useState(0);
  const verificationHandled = useRef(false);
  const initialHome = useRef<HomeBootstrap | null>(null);
  const bootstrapFeedConsumed = useRef(false);
  const skipInitialNotificationRefresh = useRef(false);

  const api = useCallback(
    async <T,>(path: string, options: RequestInit = {}): Promise<T> => {
      const response = await fetch(`${apiBase}${path}`, {
        ...options,
        credentials: "include",
        headers: {
          "Content-Type": "application/json",
          ...(options.headers || {}),
        },
      });
      const payload = response.status === 204 ? null : await response.json();
      if (!response.ok) throw new Error(payload?.error || "Midagi läks valesti");
      return payload as T;
    },
    [apiBase],
  );

  useEffect(() => {
    localStorage.removeItem("pourlog-token");
    localStorage.removeItem("pourlog-api");
    const captureInstall = (event: Event) => {
      event.preventDefault();
      setInstallPrompt(event);
    };
    window.addEventListener("beforeinstallprompt", captureInstall);
    if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js");
    return () => window.removeEventListener("beforeinstallprompt", captureInstall);
  }, []);

  useEffect(() => {
    api<HomeBootstrap>("/bootstrap")
      .then((result) => {
        initialHome.current = result;
        bootstrapFeedConsumed.current = false;
        skipInitialNotificationRefresh.current = true;
        setNotificationCount(result.notificationCount);
        setUser(result.user);
      })
      .catch(() => setUser(null))
      .finally(() => setSessionChecked(true));
  }, [api]);

  useEffect(() => {
    if (verificationHandled.current) return;
    const params = new URLSearchParams(window.location.search);
    const verificationToken = params.get("verify");
    if (!verificationToken) return;
    verificationHandled.current = true;
    params.delete("verify");
    const cleanUrl = `${window.location.pathname}${params.size ? `?${params}` : ""}${window.location.hash}`;
    window.history.replaceState({}, "", cleanUrl);
    api<{ verified: boolean; user: User }>("/auth/verify-email", {
      method: "POST",
      body: JSON.stringify({ token: verificationToken }),
    })
      .then((result) => {
        setUser((current) => current?.id === result.user.id ? result.user : current);
        setError("");
        setNotice("E-post on kinnitatud. Aitäh!");
      })
      .catch((caught) => {
        setError(caught instanceof Error ? caught.message : "E-posti kinnitamine ebaõnnestus");
      });
  }, [api]);

  useEffect(() => {
    if (!user) return;
    const refresh = () => {
      api<NotificationItem[]>("/notifications")
        .then((rows) => setNotificationCount(rows.filter((row) => !row.readAt).length))
        .catch(() => undefined);
    };
    if (skipInitialNotificationRefresh.current) {
      skipInitialNotificationRefresh.current = false;
    } else {
      refresh();
    }
    const timer = window.setInterval(refresh, 30_000);
    return () => window.clearInterval(timer);
  }, [user, api]);

  function saveSession(nextUser: User) {
    initialHome.current = null;
    bootstrapFeedConsumed.current = true;
    setUser(nextUser);
    setSessionChecked(true);
  }

  async function logout() {
    try {
      await api("/auth/logout", { method: "POST" });
    } catch {
      // The local signed-in view is cleared even if the network is unavailable.
    }
    setUser(null);
    initialHome.current = null;
  }

  async function deleteAccount() {
    const confirmation = window.prompt(
      "See kustutab jäädavalt sinu konto, postitused, kommentaarid ja sõprussuhted. Kinnituseks kirjuta KUSTUTA",
    );
    if (confirmation === null) return;
    if (confirmation !== "KUSTUTA") {
      setError("Kontot ei kustutatud. Kinnituseks tuleb kirjutada KUSTUTA.");
      return;
    }
    try {
      await api("/me", {
        method: "DELETE",
        body: JSON.stringify({ confirmation }),
      });
      setUser(null);
      initialHome.current = null;
      bootstrapFeedConsumed.current = true;
      setNotice("Sinu konto ja andmed on kustutatud.");
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Konto kustutamine ebaõnnestus");
    }
  }

  async function resendVerification() {
    setError("");
    try {
      await api("/auth/resend-verification", { method: "POST" });
      setNotice("Uus kinnituskiri saadeti sinu e-postile.");
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Kinnituskirja saatmine ebaõnnestus");
    }
  }

  async function installApp() {
    if (!installPrompt) {
      setNotice("Ava brauseri menüü ja vali „Installi rakendus” või „Lisa avakuvale”.");
      return;
    }
    await (installPrompt as Event & { prompt: () => Promise<void> }).prompt();
    setInstallPrompt(null);
  }

  const markNotificationsRead = useCallback(() => setNotificationCount(0), []);
  const openFriends = useCallback(() => setTab("friends"), []);
  const consumeBootstrapFeed = useCallback(() => {
    bootstrapFeedConsumed.current = true;
  }, []);

  if (!sessionChecked) return null;

  if (!user) {
    return (
      <>
        {(notice || error) && (
          <div className={`toast ${error ? "error" : ""}`}>
            <span>{error || notice}</span>
            <button onClick={() => { setNotice(""); setError(""); }}>×</button>
          </div>
        )}
        <AuthScreen api={api} onAuthenticated={saveSession} />
      </>
    );
  }

  return (
    <main className="app-shell">
      <header className="topbar">
        <button className="wordmark" onClick={() => setTab("feed")} aria-label="Sipsteri avaleht">
          Sip<span>ster</span>
        </button>
        <div className="header-actions">
          <button className="install-button" onClick={installApp}>
            Paigalda äpp
          </button>
          <button
            className={`notification-button ${tab === "notifications" ? "active" : ""}`}
            onClick={() => setTab("notifications")}
            aria-label={`Teavitused${notificationCount ? `, ${notificationCount} lugemata` : ""}`}
          >
            <span aria-hidden="true">🔔</span>
            {notificationCount > 0 && <strong>{notificationCount > 99 ? "99+" : notificationCount}</strong>}
          </button>
          <button className="avatar" onClick={() => setTab("profile")} aria-label="Ava profiil">
            {user.avatarUrl
              ? <img src={user.avatarUrl} alt="Sinu profiilipilt" />
              : user.displayName.slice(0, 1).toUpperCase()}
          </button>
        </div>
      </header>

      {(notice || error) && (
        <div className={`toast ${error ? "error" : ""}`}>
          <span>{error || notice}</span>
          <button onClick={() => { setNotice(""); setError(""); }}>×</button>
        </div>
      )}

      <section className="content">
        {!user.emailVerified && (
          <div className="email-verification-banner">
            <div>
              <strong>Kinnita oma e-post</strong>
              <span>Saatsime kinnituse aadressile {user.email}.</span>
            </div>
            <button onClick={resendVerification}>Saada uuesti</button>
          </div>
        )}
        {tab === "feed" && (
          <Feed
            api={api}
            user={user}
            initialData={bootstrapFeedConsumed.current ? null : initialHome.current}
            onInitialDataUsed={consumeBootstrapFeed}
            onLog={() => setTab("log")}
            onError={setError}
          />
        )}
        {tab === "log" && (
          <LogDrink
            api={api}
            onSuccess={(message) => {
              setNotice(message);
              setError("");
              setTab("feed");
            }}
            onError={setError}
          />
        )}
        {tab === "store" && <Store api={api} />}
        {tab === "friends" && <Friends api={api} onError={setError} onNotice={setNotice} />}
        {tab === "notifications" && (
          <Notifications
            api={api}
            onRead={markNotificationsRead}
            onOpenFriends={openFriends}
          />
        )}
        {tab === "profile" && (
          <Profile
            user={user}
            api={api}
            onUserUpdated={setUser}
            onNotice={setNotice}
            onError={setError}
            onInstall={installApp}
            onLogout={logout}
            onDeleteAccount={deleteAccount}
          />
        )}
      </section>

      <nav className="bottom-nav" aria-label="Põhinavigatsioon">
        {[
          ["feed", "⌂", "Voog"],
          ["store", "⌕", "Avasta"],
          ["log", "+", "Logi"],
          ["friends", "◎", "Sõbrad"],
          ["profile", "◌", "Mina"],
        ].map(([id, icon, label]) => (
          <button key={id} className={tab === id ? "active" : ""} onClick={() => setTab(id)}>
            <span className={id === "log" ? "log-icon" : ""}>{icon}</span>
            <small>{label}</small>
          </button>
        ))}
      </nav>
    </main>
  );
}

function Notifications({
  api,
  onRead,
  onOpenFriends,
}: {
  api: <T,>(path: string, options?: RequestInit) => Promise<T>;
  onRead: () => void;
  onOpenFriends: () => void;
}) {
  const [items, setItems] = useState<NotificationItem[] | null>(null);
  const [pushStatus, setPushStatus] = useState<"checking" | "ready" | "enabled" | "denied" | "unsupported">("checking");
  const [pushMessage, setPushMessage] = useState("");
  const [pushBusy, setPushBusy] = useState(false);

  useEffect(() => {
    api<NotificationItem[]>("/notifications")
      .then(async (rows) => {
        setItems(rows);
        if (rows.some((row) => !row.readAt)) {
          await api("/notifications/read", { method: "PATCH" });
          setItems(rows.map((row) => ({ ...row, readAt: row.readAt || new Date().toISOString() })));
          onRead();
        }
      })
      .catch(() => setItems([]));
  }, [api, onRead]);

  useEffect(() => {
    if (!("serviceWorker" in navigator) || !("PushManager" in window) || !("Notification" in window)) {
      setPushStatus("unsupported");
      return;
    }
    navigator.serviceWorker.ready
      .then((registration) => registration.pushManager.getSubscription())
      .then((subscription) => {
        if (subscription) setPushStatus("enabled");
        else setPushStatus(Notification.permission === "denied" ? "denied" : "ready");
      })
      .catch(() => setPushStatus("unsupported"));
  }, []);

  async function enablePush() {
    setPushBusy(true);
    setPushMessage("");
    try {
      const standalone = window.matchMedia("(display-mode: standalone)").matches
        || (navigator as Navigator & { standalone?: boolean }).standalone === true;
      if (!standalone && /iPhone|iPad|iPod/i.test(navigator.userAgent)) {
        throw new Error("Ava Sipster avakuvale lisatud äpist ja proovi uuesti.");
      }
      const permission = await Notification.requestPermission();
      if (permission !== "granted") {
        setPushStatus("denied");
        throw new Error("Teavituste luba jäi andmata. Seda saad muuta iPhone'i seadetes.");
      }
      const { publicKey } = await api<{ publicKey: string }>("/push/public-key");
      const registration = await navigator.serviceWorker.ready;
      const existing = await registration.pushManager.getSubscription();
      const subscription = existing || await registration.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: urlBase64ToArrayBuffer(publicKey),
      });
      await api("/push/subscribe", {
        method: "POST",
        body: JSON.stringify(subscription.toJSON()),
      });
      setPushStatus("enabled");
      setPushMessage("Telefoni teavitused on lubatud.");
    } catch (caught) {
      setPushMessage(caught instanceof Error ? caught.message : "Teavituste lubamine ebaõnnestus.");
    } finally {
      setPushBusy(false);
    }
  }

  async function disablePush() {
    setPushBusy(true);
    setPushMessage("");
    try {
      const registration = await navigator.serviceWorker.ready;
      const subscription = await registration.pushManager.getSubscription();
      if (subscription) {
        await api("/push/subscribe", {
          method: "DELETE",
          body: JSON.stringify({ endpoint: subscription.endpoint }),
        });
        await subscription.unsubscribe();
      }
      setPushStatus("ready");
      setPushMessage("Telefoni teavitused on välja lülitatud.");
    } catch (caught) {
      setPushMessage(caught instanceof Error ? caught.message : "Teavituste muutmine ebaõnnestus.");
    } finally {
      setPushBusy(false);
    }
  }

  function message(item: NotificationItem) {
    if (item.type === "REACTION") {
      return `pani sinu ${item.drinkName || "joogi"} postitusele südame.`;
    }
    if (item.type === "COMMENT") {
      return `vastas sinu ${item.drinkName || "joogi"} postitusele.`;
    }
    if (item.type === "FRIEND_REQUEST") return "saatis sulle sõbrakutse.";
    return "võttis sinu sõbrakutse vastu.";
  }

  return (
    <div className="notifications-page">
      <div className="page-heading">
        <p className="eyebrow">SINU UUDISED</p>
        <h2>Teavitused</h2>
      </div>
      <section className="push-card">
        <div>
          <strong>Telefoni teavitused</strong>
          <p>
            {pushStatus === "enabled"
              ? "Südamed, kommentaarid ja sõbrakutsed võivad ilmuda sinu lukustuskuvale."
              : "Luba märguanded, et sa ei peaks uudiste nägemiseks äppi avama."}
          </p>
          {pushMessage && <small>{pushMessage}</small>}
          {pushStatus === "denied" && !pushMessage && (
            <small>Luba Sipsteri teavitused iPhone'i Settings → Notifications alt.</small>
          )}
          {pushStatus === "unsupported" && (
            <small>iPhone'is lisa Sipster esmalt avakuvale ja ava äpp sealt.</small>
          )}
        </div>
        {pushStatus === "enabled" ? (
          <button disabled={pushBusy} onClick={disablePush}>Lülita välja</button>
        ) : (
          <button
            disabled={pushBusy || pushStatus === "checking" || pushStatus === "denied" || pushStatus === "unsupported"}
            onClick={enablePush}
          >
            {pushBusy ? "Luban…" : "Luba teavitused"}
          </button>
        )}
      </section>
      {items === null && <div className="empty-card">Laen teavitusi…</div>}
      {items?.length === 0 && (
        <div className="empty-card hero-empty">
          <span className="notification-empty-icon">🔔</span>
          <h3>Praegu on siin vaikne.</h3>
          <p>Uued südamed, kommentaarid ja sõbrakutsed ilmuvad siia.</p>
        </div>
      )}
      <div className="notification-list">
        {items?.map((item) => (
          <button
            className={`notification-card ${item.readAt ? "" : "unread"}`}
            key={item.id}
            onClick={item.type.includes("FRIEND") ? onOpenFriends : undefined}
          >
            <span className="notification-avatar">{item.actorDisplayName.slice(0, 1)}</span>
            <span className="notification-copy">
              <span><strong>{item.actorDisplayName}</strong> {message(item)}</span>
              <small>@{item.actorUsername} · {timeAgo(item.createdAt)}</small>
            </span>
            {!item.readAt && <span className="unread-dot" aria-label="Lugemata" />}
          </button>
        ))}
      </div>
    </div>
  );
}

function AuthScreen({
  api,
  onAuthenticated,
}: {
  api: <T,>(path: string, options?: RequestInit) => Promise<T>;
  onAuthenticated: (user: User) => void;
}) {
  const [mode, setMode] = useState<"login" | "register" | "forgot" | "reset">("login");
  const [resetToken, setResetToken] = useState("");
  const [form, setForm] = useState({
    username: "",
    email: "",
    password: "",
    displayName: "",
  });
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const token = params.get("reset");
    if (token) {
      setResetToken(token);
      setMode("reset");
    }
  }, []);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    setMessage("");
    try {
      if (mode === "forgot") {
        const result = await api<{ message: string }>("/auth/forgot-password", {
          method: "POST",
          body: JSON.stringify({ email: form.email }),
        });
        setMessage(result.message);
        return;
      }
      if (mode === "reset") {
        await api("/auth/reset-password", {
          method: "POST",
          body: JSON.stringify({ token: resetToken, password: form.password }),
        });
        const params = new URLSearchParams(window.location.search);
        params.delete("reset");
        window.history.replaceState({}, "", `${window.location.pathname}${params.size ? `?${params}` : ""}`);
        setForm({ ...form, password: "" });
        setMode("login");
        setMessage("Parool on muudetud. Nüüd saad sisse logida.");
        return;
      }
      const result = await api<{ token: string; user: User }>(`/auth/${mode}`, {
        method: "POST",
        body: JSON.stringify(
          mode === "login"
            ? { username: form.username, password: form.password }
            : form,
        ),
      });
      onAuthenticated(result.user);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Sisselogimine ebaõnnestus");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="auth-page">
      <section className="auth-brand">
        <div className="sip-mark" aria-hidden="true"><span /></div>
        <p className="eyebrow">SINU MAITSE. SINU INIMESED.</p>
        <h1>Jäta iga hea<br />valamine meelde.</h1>
        <p className="auth-intro">
          Hinda jooke, vaata sõprade lemmikuid ja leia poeriiulilt midagi päriselt head.
        </p>
        <div className="auth-stats">
          <div><strong>5.0</strong><span>täpne hinnang</span></div>
          <div><strong>∞</strong><span>häid avastusi</span></div>
        </div>
      </section>

      <section className="auth-panel">
        <div className="auth-logo">Sip<span>ster</span></div>
        {(mode === "login" || mode === "register") ? (
          <div className="segmented">
            <button className={mode === "login" ? "active" : ""} onClick={() => setMode("login")}>
              Logi sisse
            </button>
            <button className={mode === "register" ? "active" : ""} onClick={() => setMode("register")}>
              Loo konto
            </button>
          </div>
        ) : (
          <div className="auth-flow-title">
            <button type="button" onClick={() => setMode("login")}>← Tagasi</button>
            <h2>{mode === "forgot" ? "Taasta parool" : "Määra uus parool"}</h2>
          </div>
        )}
        <form onSubmit={submit}>
          {mode === "register" && (
            <>
              <label>
                Nimi
                <input
                  required
                  value={form.displayName}
                  onChange={(e) => setForm({ ...form, displayName: e.target.value })}
                  placeholder="Kuidas sõbrad sind näevad?"
                />
              </label>
              <label>
                E-post
                <input
                  required
                  type="email"
                  value={form.email}
                  onChange={(e) => setForm({ ...form, email: e.target.value })}
                  placeholder="sina@email.ee"
                />
              </label>
            </>
          )}
          {mode === "forgot" && (
            <label>
              Konto e-post
              <input required type="email" value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} placeholder="sina@email.ee" />
            </label>
          )}
          {(mode === "login" || mode === "register") && (
            <label>
              Kasutajanimi
              <input required minLength={mode === "register" ? 3 : 1} value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} placeholder="kasutajanimi" />
            </label>
          )}
          {mode !== "forgot" && (
            <label>
              Parool
              <input required minLength={mode === "reset" || mode === "register" ? 10 : 1} type="password" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} placeholder={mode === "reset" || mode === "register" ? "vähemalt 10 märki" : "parool"} />
            </label>
          )}
          {error && <p className="form-error">{error}</p>}
          {message && <p className="form-success">{message}</p>}
          <button className="primary-button" disabled={busy}>
            {busy ? "Oota…" : mode === "login" ? "Sisene Sipsterisse" : mode === "register" ? "Alusta logimist" : mode === "forgot" ? "Saada taastamislink" : "Muuda parool"}
          </button>
          {mode === "login" && (
            <button className="text-button" type="button" onClick={() => { setMode("forgot"); setError(""); setMessage(""); }}>
              Unustasid parooli?
            </button>
          )}
        </form>
      </section>
    </main>
  );
}

function Feed({
  api,
  user,
  initialData,
  onInitialDataUsed,
  onLog,
  onError,
}: {
  api: <T,>(path: string, options?: RequestInit) => Promise<T>;
  user: User;
  initialData: HomeBootstrap | null;
  onInitialDataUsed: () => void;
  onLog: () => void;
  onError: (message: string) => void;
}) {
  const startedWithInitialData = useRef(Boolean(initialData));
  const [items, setItems] = useState<FeedItem[] | null>(initialData?.feed.items ?? null);
  const [leaderboard, setLeaderboard] = useState<{ displayName: string; checkInCount: number }[]>(initialData?.leaderboard ?? []);
  const [openComments, setOpenComments] = useState<string | null>(null);
  const [comments, setComments] = useState<Record<string, Comment[]>>({});
  const [commentDrafts, setCommentDrafts] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const [hasMore, setHasMore] = useState(initialData?.feed.hasMore ?? false);
  const [nextOffset, setNextOffset] = useState(initialData?.feed.nextOffset ?? 0);
  const [loadingMore, setLoadingMore] = useState(false);

  const load = useCallback(() => {
    Promise.all([
      api<FeedResponse | FeedItem[]>("/feed?page=1&limit=10&offset=0"),
      api<{ displayName: string; checkInCount: number }[]>("/leaderboard"),
    ]).then(([feed, leaders]) => {
      const page = Array.isArray(feed)
        ? { items: feed, hasMore: false, nextOffset: feed.length }
        : feed;
      setItems(page.items);
      setHasMore(page.hasMore);
      setNextOffset(page.nextOffset);
      setLeaderboard(leaders);
    });
  }, [api]);

  useEffect(() => {
    if (startedWithInitialData.current) {
      onInitialDataUsed();
      return;
    }
    load();
  }, [load, onInitialDataUsed]);

  async function loadMore() {
    setLoadingMore(true);
    onError("");
    try {
      const page = await api<FeedResponse>(`/feed?page=1&limit=10&offset=${nextOffset}`);
      setItems((current) => [...(current || []), ...page.items]);
      setHasMore(page.hasMore);
      setNextOffset(page.nextOffset);
    } catch (caught) {
      onError(caught instanceof Error ? caught.message : "Postituste laadimine ebaõnnestus");
    } finally {
      setLoadingMore(false);
    }
  }

  async function like(checkinId: string) {
    const isLiked = Boolean(items?.find((item) => item.id === checkinId)?.likedByMe);
    setBusy(`like-${checkinId}`);
    onError("");
    try {
      await api(`/checkins/${checkinId}/reactions`, {
        method: isLiked ? "DELETE" : "POST",
        ...(isLiked ? {} : { body: JSON.stringify({ emoji: "❤️" }) }),
      });
      const reactions = await api<Reaction[]>(`/checkins/${checkinId}/reactions`);
      setItems((current) =>
        current?.map((item) =>
          item.id === checkinId
            ? { ...item, reactionCount: reactions.length, likedByMe: !isLiked }
            : item,
        ) || current,
      );
    } catch (caught) {
      onError(caught instanceof Error ? caught.message : "Reaktsiooni lisamine ebaõnnestus");
    } finally {
      setBusy(null);
    }
  }

  async function toggleComments(checkinId: string) {
    if (openComments === checkinId) {
      setOpenComments(null);
      return;
    }
    setOpenComments(checkinId);
    onError("");
    try {
      const rows = await api<Comment[]>(`/checkins/${checkinId}/comments`);
      setComments((current) => ({ ...current, [checkinId]: rows }));
    } catch (caught) {
      onError(caught instanceof Error ? caught.message : "Kommentaaride laadimine ebaõnnestus");
    }
  }

  async function sendComment(event: FormEvent, checkinId: string) {
    event.preventDefault();
    const body = (commentDrafts[checkinId] || "").trim();
    if (!body) return;
    setBusy(`comment-${checkinId}`);
    onError("");
    try {
      await api(`/checkins/${checkinId}/comments`, {
        method: "POST",
        body: JSON.stringify({ body }),
      });
      const rows = await api<Comment[]>(`/checkins/${checkinId}/comments`);
      setComments((current) => ({ ...current, [checkinId]: rows }));
      setCommentDrafts((current) => ({ ...current, [checkinId]: "" }));
      setItems((current) =>
        current?.map((item) =>
          item.id === checkinId ? { ...item, commentCount: rows.length } : item,
        ) || current,
      );
    } catch (caught) {
      onError(caught instanceof Error ? caught.message : "Kommentaari saatmine ebaõnnestus");
    } finally {
      setBusy(null);
    }
  }

  async function editPost(item: FeedItem) {
    const note = window.prompt("Muuda postituse teksti", item.note || "");
    if (note === null) return;
    const ratingText = window.prompt("Muuda hinnangut (1–5)", String(item.rating));
    if (ratingText === null) return;
    const rating = Number(ratingText.replace(",", "."));
    if (!Number.isFinite(rating) || rating < 1 || rating > 5) {
      onError("Hinnang peab olema 1 kuni 5.");
      return;
    }
    const visibility = window.prompt(
      "Nähtavus: PUBLIC, FRIENDS või PRIVATE",
      item.visibility || "FRIENDS",
    )?.toUpperCase();
    if (!visibility) return;
    if (!["PUBLIC", "FRIENDS", "PRIVATE"].includes(visibility)) {
      onError("Nähtavus peab olema PUBLIC, FRIENDS või PRIVATE.");
      return;
    }
    try {
      await api(`/checkins/${item.id}`, {
        method: "PATCH",
        body: JSON.stringify({ note, rating, visibility }),
      });
      load();
    } catch (caught) {
      onError(caught instanceof Error ? caught.message : "Postituse muutmine ebaõnnestus");
    }
  }

  async function deletePost(item: FeedItem) {
    if (!window.confirm(`Kas kustutada postitus „${item.drinkName}“?`)) return;
    try {
      await api(`/checkins/${item.id}`, { method: "DELETE" });
      setItems((current) => current?.filter((row) => row.id !== item.id) || current);
    } catch (caught) {
      onError(caught instanceof Error ? caught.message : "Postituse kustutamine ebaõnnestus");
    }
  }

  async function reportPost(item: FeedItem) {
    const reason = window.prompt("Miks soovid sellest postitusest teatada?");
    if (!reason?.trim()) return;
    try {
      await api("/reports", {
        method: "POST",
        body: JSON.stringify({ checkInId: item.id, reason: reason.trim() }),
      });
      window.alert("Aitäh. Teade on salvestatud ülevaatamiseks.");
    } catch (caught) {
      onError(caught instanceof Error ? caught.message : "Teatamine ebaõnnestus");
    }
  }

  return (
    <div className="page-grid">
      <div>
        <div className="welcome-row">
          <div>
            <p className="eyebrow">TERE, {user.displayName.toUpperCase()}</p>
            <h2>Mis täna klaasis?</h2>
          </div>
          <button className="round-add" onClick={onLog}>+</button>
        </div>

        {items === null && <div className="empty-card">Laen sinu voogu…</div>}
        {items?.length === 0 && (
          <div className="empty-card hero-empty">
            <span className="sip-mark small" aria-hidden="true"><span /></span>
            <h3>Sinu esimene pour ootab.</h3>
            <p>Lisa jook ja anna sellele aus hinnang. Siia tekib sinu ja sõprade maitsevoog.</p>
            <button className="primary-button compact-button" onClick={onLog}>Logi esimene jook</button>
          </div>
        )}
        <div className="feed-list">
          {items?.map((item) => (
            <article className="feed-card" key={item.id}>
              <div className="feed-person">
                <Avatar user={item} />
                <div>
                  <strong>{item.displayName}</strong>
                  <span>@{item.username} · {timeAgo(item.createdAt)}</span>
                </div>
                <span className="category-tag">{CATEGORY_LABELS[item.category] || item.category}</span>
              </div>
              {(item.hasPhoto || item.photoUrl) && (
                <img
                  src={item.photoUrl || `/api/checkins/${item.id}/photo`}
                  alt={`${item.drinkName} foto`}
                  loading="lazy"
                  decoding="async"
                />
              )}
              <div className="feed-body">
                <div className="drink-title-row">
                  <h3>{item.drinkName}</h3>
                  <Stars value={item.rating} />
                </div>
                {item.note && <p>“{item.note}”</p>}
                <div className="social-row">
                  <button
                    className={item.likedByMe ? "liked" : ""}
                    disabled={busy === `like-${item.id}`}
                    onClick={() => like(item.id)}
                    aria-label={item.likedByMe
                      ? `Eemalda ${item.displayName} postituselt süda`
                      : `Pane ${item.displayName} postitusele süda`}
                  >
                    {item.likedByMe ? "♥" : "♡"} {item.reactionCount || ""}
                  </button>
                  <button
                    className={openComments === item.id ? "active" : ""}
                    onClick={() => toggleComments(item.id)}
                    aria-expanded={openComments === item.id}
                  >
                    Vasta {item.commentCount || ""}
                  </button>
                  {item.userId === user.id ? (
                    <>
                      <button onClick={() => editPost(item)}>Muuda</button>
                      <button className="danger-link" onClick={() => deletePost(item)}>Kustuta</button>
                    </>
                  ) : (
                    <button className="subtle-link" onClick={() => reportPost(item)}>Teata</button>
                  )}
                </div>
                {openComments === item.id && (
                  <div className="comments-panel">
                    {(comments[item.id] || []).map((comment) => (
                      <div className="comment" key={comment.id}>
                        <strong>{comment.displayName}</strong>
                        <span>{comment.body}</span>
                      </div>
                    ))}
                    {(comments[item.id] || []).length === 0 && (
                      <p className="no-comments">Ole esimene, kes vastab.</p>
                    )}
                    <form onSubmit={(event) => sendComment(event, item.id)}>
                      <input
                        value={commentDrafts[item.id] || ""}
                        onChange={(event) =>
                          setCommentDrafts((current) => ({
                            ...current,
                            [item.id]: event.target.value,
                          }))
                        }
                        maxLength={500}
                        placeholder="Kirjuta vastus…"
                        aria-label="Kirjuta vastus"
                      />
                      <button
                        type="submit"
                        disabled={busy === `comment-${item.id}` || !(commentDrafts[item.id] || "").trim()}
                      >
                        Saada
                      </button>
                    </form>
                  </div>
                )}
              </div>
            </article>
          ))}
        </div>
        {items !== null && hasMore && (
          <button className="load-more-button" onClick={loadMore} disabled={loadingMore}>
            {loadingMore ? "Laen…" : "Laadi rohkem"}
          </button>
        )}
      </div>

      <aside className="side-card">
        <p className="eyebrow">SINU RING</p>
        <h3>Top logijad</h3>
        {leaderboard.map((row, index) => (
          <div className="leader-row" key={`${row.displayName}-${index}`}>
            <span>{String(index + 1).padStart(2, "0")}</span>
            <strong>{row.displayName}</strong>
            <em>{row.checkInCount} pouri</em>
          </div>
        ))}
        {!leaderboard.length && <p className="muted">Lisa sõpru, et näha ühist edetabelit.</p>}
      </aside>
    </div>
  );
}

function LogDrink({
  api,
  onSuccess,
  onError,
}: {
  api: <T,>(path: string, options?: RequestInit) => Promise<T>;
  onSuccess: (message: string) => void;
  onError: (message: string) => void;
}) {
  const [photoUrl, setPhotoUrl] = useState<string | null>(null);
  const [photoBusy, setPhotoBusy] = useState(false);
  const [drinkName, setDrinkName] = useState("");
  const [category, setCategory] = useState("BEER");
  const [rating, setRating] = useState(4);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);

  async function preparePhoto(file: File) {
    setPhotoBusy(true);
    try {
      const objectUrl = URL.createObjectURL(file);
      const image = new Image();
      image.src = objectUrl;
      await new Promise<void>((resolve, reject) => {
        image.onload = () => resolve();
        image.onerror = () => reject(new Error("Pilti ei saanud avada"));
      });
      const maxEdge = 960;
      const scale = Math.min(1, maxEdge / Math.max(image.width, image.height));
      const canvas = document.createElement("canvas");
      canvas.width = Math.round(image.width * scale);
      canvas.height = Math.round(image.height * scale);
      const context = canvas.getContext("2d");
      if (!context) throw new Error("Pilti ei saanud töödelda");
      context.drawImage(image, 0, 0, canvas.width, canvas.height);
      setPhotoUrl(canvas.toDataURL("image/jpeg", 0.7));
      URL.revokeObjectURL(objectUrl);
    } catch (caught) {
      onError(caught instanceof Error ? caught.message : "Pildi lisamine ebaõnnestus");
    } finally {
      setPhotoBusy(false);
    }
  }

  function handlePhoto(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    if (file) preparePhoto(file);
  }

  async function submit() {
    if (!photoUrl || !drinkName.trim()) return;
    setBusy(true);
    try {
      const created = await api<{ id: string }>("/drinks", {
        method: "POST",
        body: JSON.stringify({ name: drinkName.trim(), category }),
      });
      await api("/checkins", {
        method: "POST",
        body: JSON.stringify({
          drinkId: created.id,
          photoUrl,
          rating,
          note: note.trim() || undefined,
        }),
      });
      onSuccess(`${drinkName.trim()} on logitud. Mõnus!`);
    } catch (caught) {
      onError(caught instanceof Error ? caught.message : "Logimine ebaõnnestus");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="narrow-page">
      <p className="eyebrow">UUS SISSEKANNE</p>
      <h2>Pildista. Hinda. Mäleta.</h2>
      <div className="log-steps" aria-label="Joogi lisamise sammud">
        <span className="active">1 · Foto</span>
        <span className={photoUrl ? "active" : ""}>2 · Jook</span>
        <span className={photoUrl && drinkName.trim() ? "active" : ""}>3 · Hinnang</span>
      </div>

      {!photoUrl ? (
        <div className="camera-first">
          <div className="camera-frame" aria-hidden="true">
            <div className="camera-lens" />
            <span>S</span>
          </div>
          <h3>Alusta joogist pildiga.</h3>
          <p>Telefonis avaneb tagakaamera. Tee pilt nii, et pudel, purk või klaas jääb hästi näha.</p>
          <label className="camera-button">
            {photoBusy ? "Töötlen pilti…" : "Ava kaamera"}
            <input type="file" accept="image/*" capture="environment" onChange={handlePhoto} disabled={photoBusy} />
          </label>
          <small>Arvutis saad kaamerapildi asemel valida pildifaili.</small>
        </div>
      ) : (
        <>
          <div className="photo-review">
            <img src={photoUrl} alt="Lisatava joogi foto" decoding="async" />
            <label className="retake-button">
              Tee uus pilt
              <input type="file" accept="image/*" capture="environment" onChange={handlePhoto} />
            </label>
          </div>
          <div className="drink-details-panel">
            <label>
              Joogi nimi
              <input autoFocus value={drinkName} onChange={(e) => setDrinkName(e.target.value)} placeholder="Näiteks Test Lager" />
            </label>
            <div>
              <p className="field-caption">Kategooria</p>
              <div className="category-picker">
                {Object.entries(CATEGORY_LABELS).map(([key, label]) => (
                  <button type="button" key={key} className={category === key ? "active" : ""} onClick={() => setCategory(key)}>
                    {label}
                  </button>
                ))}
              </div>
            </div>
          </div>
          <div className="rating-panel">
            <div className="rating-number">{rating.toFixed(1)}</div>
            <p>Kui hea see oli?</p>
            <input className="rating-range" type="range" min="1" max="5" step="0.5" value={rating} onChange={(e) => setRating(Number(e.target.value))} />
            <div className="range-labels"><span>Ei kordaks</span><span>Uus lemmik</span></div>
            <label>
              Maitsemärge <small>(vabatahtlik)</small>
              <textarea rows={4} maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} placeholder="Mis jäi meelde?" />
            </label>
            <button className="primary-button" disabled={busy || !drinkName.trim()} onClick={submit}>
              {busy ? "Salvestan…" : "Salvesta pour"}
            </button>
          </div>
        </>
      )}
    </div>
  );
}

function Store({ api }: { api: <T,>(path: string, options?: RequestInit) => Promise<T> }) {
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState("");
  const [results, setResults] = useState<Drink[] | null>(null);

  const search = useCallback(async (value: string, selectedCategory: string) => {
    setQuery(value);
    setCategory(selectedCategory);
    if (value.trim().length < 2) return setResults(null);
    const params = new URLSearchParams({ q: value });
    if (selectedCategory) params.set("category", selectedCategory);
    setResults(await api<Drink[]>(`/drinks/search?${params}`));
  }, [api]);

  return (
    <div className="wide-page">
      <p className="eyebrow">POERIIULI SPIKKER</p>
      <h2>Vali targemini.</h2>
      <p className="page-lead">Vaata kogukonna ja oma sõprade hinnanguid kõrvuti.</p>
      <div className="store-search">
        <input value={query} onChange={(e) => search(e.target.value, category)} placeholder="Otsi veini, õlut, kokteili…" />
        <div className="category-picker">
          <button className={!category ? "active" : ""} onClick={() => search(query, "")}>Kõik</button>
          {Object.entries(CATEGORY_LABELS).map(([key, label]) => (
            <button key={key} className={category === key ? "active" : ""} onClick={() => search(query, key)}>
              {label}
            </button>
          ))}
        </div>
      </div>
      {results?.length === 0 && <div className="empty-card">Seda jooki pole veel kataloogis.</div>}
      <div className="drink-grid">
        {results?.map((drink) => (
          <article className="drink-card" key={drink.id}>
            <div className="drink-card-top">
              <span className="category-tag">{CATEGORY_LABELS[drink.category]}</span>
              {drink.sponsored && <span className="sponsored">SOOVITATUD</span>}
            </div>
            <h3>{drink.name}</h3>
            <p>{drink.brand || "Sõltumatu leid"}{drink.region ? ` · ${drink.region}` : ""}</p>
            <div className="score-row">
              <div><Stars value={drink.avgRating || 0} /><small>{drink.ratingsCount} hinnangut</small></div>
              {drink.friendsAvgRating != null && (
                <div className="friend-score"><strong>{drink.friendsAvgRating.toFixed(1)}</strong><small>sõprade keskmine</small></div>
              )}
            </div>
          </article>
        ))}
      </div>
    </div>
  );
}

function Friends({
  api,
  onError,
  onNotice,
}: {
  api: <T,>(path: string, options?: RequestInit) => Promise<T>;
  onError: (message: string) => void;
  onNotice: (message: string) => void;
}) {
  const [friends, setFriends] = useState<Friend[]>([]);
  const [incoming, setIncoming] = useState<Incoming[]>([]);
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<UserSearchResult[]>([]);
  const [selected, setSelected] = useState<PublicProfile | null>(null);
  const [status, setStatus] = useState("");

  const load = useCallback(async () => {
    const [friendRows, requests] = await Promise.all([
      api<Friend[]>("/friends"),
      api<Incoming[]>("/friends/requests/incoming"),
    ]);
    setFriends(friendRows);
    setIncoming(requests);
  }, [api]);

  useEffect(() => {
    const refresh = async () => load();
    void refresh();
  }, [load]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      if (query.trim().length < 2) return setResults([]);
      api<UserSearchResult[]>(`/users/search?q=${encodeURIComponent(query.trim())}`)
        .then(setResults)
        .catch((caught) => onError(caught instanceof Error ? caught.message : "Otsing ebaõnnestus"));
    }, 250);
    return () => window.clearTimeout(timer);
  }, [api, onError, query]);

  async function send(username: string) {
    try {
      const result = await api<{ status: string }>("/friends/requests", {
        method: "POST",
        body: JSON.stringify({ username }),
      });
      setStatus(result.status === "ACCEPTED" ? "Olete nüüd sõbrad!" : "Sõbrakutse saadetud.");
      load();
      if (selected?.username === username) await openProfile(username);
    } catch (caught) {
      onError(caught instanceof Error ? caught.message : "Kutse saatmine ebaõnnestus");
    }
  }

  async function respond(id: string, action: "accept" | "decline") {
    await api(`/friends/requests/${id}/${action}`, { method: "POST" });
    load();
  }

  async function openProfile(username: string) {
    try {
      setSelected(await api<PublicProfile>(`/users/${encodeURIComponent(username)}`));
    } catch (caught) {
      onError(caught instanceof Error ? caught.message : "Profiili laadimine ebaõnnestus");
    }
  }

  async function reportUser(profile: PublicProfile) {
    const reason = window.prompt(`Miks soovid kasutajast @${profile.username} teatada?`);
    if (!reason?.trim()) return;
    await api("/reports", {
      method: "POST",
      body: JSON.stringify({ reportedUserId: profile.id, reason: reason.trim() }),
    });
    onNotice("Teade on salvestatud ülevaatamiseks.");
  }

  async function blockUser(profile: PublicProfile) {
    if (!window.confirm(`Kas blokeerida @${profile.username}? Te ei näe enam teineteise sisu.`)) return;
    await api(`/users/${profile.id}/block`, { method: "POST" });
    setSelected(null);
    setResults((current) => current.filter((row) => row.id !== profile.id));
    load();
    onNotice(`@${profile.username} on blokeeritud.`);
  }

  if (selected) {
    return (
      <div className="narrow-page">
        <button className="back-button" onClick={() => setSelected(null)}>← Tagasi otsingusse</button>
        <div className="public-profile-head">
          <Avatar user={selected} large />
          <div>
            <p className="eyebrow">KASUTAJA PROFIIL</p>
            <h2>{selected.displayName}</h2>
            <span>@{selected.username}</span>
          </div>
        </div>
        {selected.bio && <p className="profile-bio">{selected.bio}</p>}
        {!!selected.drinkPreferences?.length && (
          <div className="preference-chips">
            {selected.drinkPreferences.map((value) => <span key={value}>{value}</span>)}
          </div>
        )}
        <div className="profile-stats">
          <div><strong>{selected.stats.checkInCount}</strong><span>postitust</span></div>
          <div><strong>{Number(selected.stats.avgRating).toFixed(1)}</strong><span>keskmine hinne</span></div>
        </div>
        <div className="profile-actions">
          {selected.relationship === "NONE" && (
            <button className="primary-button" onClick={() => send(selected.username)}>Lisa sõbraks</button>
          )}
          {selected.relationship === "PENDING_SENT" && <span>Sõbrakutse on ootel</span>}
          {selected.relationship === "FRIEND" && <span>✓ Te olete sõbrad</span>}
          <button className="outline-button" onClick={() => reportUser(selected)}>Teata kasutajast</button>
          <button className="outline-button danger" onClick={() => blockUser(selected)}>Blokeeri</button>
        </div>
        <section className="friend-section">
          <p className="eyebrow">VIIMASED POSTITUSED</p>
          {!selected.posts.length && <div className="empty-card">Nähtavaid postitusi pole.</div>}
          {selected.posts.map((post) => (
            <article className="profile-post" key={post.id}>
              {(post.hasPhoto || post.photoUrl) && (
                <img
                  src={post.photoUrl || `/api/checkins/${post.id}/photo`}
                  alt={`${post.drinkName} foto`}
                  loading="lazy"
                  decoding="async"
                />
              )}
              <div><strong>{post.drinkName}</strong><Stars value={post.rating} compact /></div>
              {post.note && <p>{post.note}</p>}
            </article>
          ))}
        </section>
      </div>
    );
  }

  return (
    <div className="narrow-page">
      <p className="eyebrow">SINU INIMESED</p>
      <h2>Maitse on parem koos.</h2>
      <p className="page-lead">Otsi kasutajanime või nime järgi, vaata profiili ja lisa sõbraks.</p>
      <div className="user-search">
        <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Otsi kasutajat…" />
        {!!results.length && (
          <div className="user-results">
            {results.map((result) => (
              <button key={result.id} onClick={() => openProfile(result.username)}>
                <Avatar user={result} />
                <span><strong>{result.displayName}</strong><small>@{result.username}</small></span>
                <em>{result.relationship === "FRIEND" ? "Sõber" : "Vaata"}</em>
              </button>
            ))}
          </div>
        )}
      </div>
      {status && <p className="success-note">{status}</p>}
      {!!incoming.length && (
        <section className="friend-section">
          <p className="eyebrow">OOTAVAD KUTSED</p>
          {incoming.map((request) => (
            <div className="friend-item" key={request.friendship_id}>
              <div className="mini-avatar">{request.display_name.slice(0, 1)}</div>
              <div><strong>{request.display_name}</strong><span>@{request.username}</span></div>
              <div className="request-actions">
                <button onClick={() => respond(request.friendship_id, "accept")}>Võta vastu</button>
                <button onClick={() => respond(request.friendship_id, "decline")}>Ei</button>
              </div>
            </div>
          ))}
        </section>
      )}
      <section className="friend-section">
        <p className="eyebrow">SINU RING · {friends.length}</p>
        {!friends.length && <div className="empty-card">Sõpru pole veel lisatud.</div>}
        {friends.map((friend) => (
          <div className="friend-item" key={friend.id}>
            <Avatar user={friend} />
            <button className="friend-profile-link" onClick={() => openProfile(friend.username)}>
              <strong>{friend.displayName}</strong><span>@{friend.username}</span>
            </button>
          </div>
        ))}
      </section>
    </div>
  );
}

function Profile({
  user,
  api,
  onUserUpdated,
  onNotice,
  onError,
  onInstall,
  onLogout,
  onDeleteAccount,
}: {
  user: User;
  api: <T,>(path: string, options?: RequestInit) => Promise<T>;
  onUserUpdated: (user: User) => void;
  onNotice: (message: string) => void;
  onError: (message: string) => void;
  onInstall: () => void;
  onLogout: () => void | Promise<void>;
  onDeleteAccount: () => void | Promise<void>;
}) {
  const [displayName, setDisplayName] = useState(user.displayName);
  const [bio, setBio] = useState(user.bio || "");
  const [preferences, setPreferences] = useState((user.drinkPreferences || []).join(", "));
  const [avatarUrl, setAvatarUrl] = useState<string | undefined>(user.avatarUrl);
  const [blockedUsers, setBlockedUsers] = useState<UserSearchResult[]>([]);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api<UserSearchResult[]>("/blocks").then(setBlockedUsers).catch(() => undefined);
  }, [api]);

  async function prepareAvatar(file: File) {
    try {
      const objectUrl = URL.createObjectURL(file);
      const image = new Image();
      image.src = objectUrl;
      await new Promise<void>((resolve, reject) => {
        image.onload = () => resolve();
        image.onerror = () => reject(new Error("Pilti ei saanud avada"));
      });
      const size = 320;
      const canvas = document.createElement("canvas");
      canvas.width = size;
      canvas.height = size;
      const context = canvas.getContext("2d");
      if (!context) throw new Error("Pilti ei saanud töödelda");
      const scale = Math.max(size / image.width, size / image.height);
      const width = image.width * scale;
      const height = image.height * scale;
      context.drawImage(image, (size - width) / 2, (size - height) / 2, width, height);
      setAvatarUrl(canvas.toDataURL("image/jpeg", 0.76));
      URL.revokeObjectURL(objectUrl);
    } catch (caught) {
      onError(caught instanceof Error ? caught.message : "Pildi töötlemine ebaõnnestus");
    }
  }

  async function saveProfile(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    onError("");
    try {
      const nextUser = await api<User>("/me", {
        method: "PATCH",
        body: JSON.stringify({
          displayName: displayName.trim(),
          bio: bio.trim(),
          avatarUrl: avatarUrl || "",
          drinkPreferences: preferences
            .split(",")
            .map((value) => value.trim())
            .filter(Boolean),
        }),
      });
      onUserUpdated(nextUser);
      onNotice("Profiil on salvestatud.");
    } catch (caught) {
      onError(caught instanceof Error ? caught.message : "Profiili salvestamine ebaõnnestus");
    } finally {
      setBusy(false);
    }
  }

  async function unblock(target: UserSearchResult) {
    await api(`/users/${target.id}/block`, { method: "DELETE" });
    setBlockedUsers((current) => current.filter((row) => row.id !== target.id));
    onNotice(`@${target.username} blokeering eemaldati.`);
  }

  return (
    <div className="narrow-page">
      <div className="profile-head">
        <Avatar user={{ displayName, avatarUrl }} large />
        <div><p className="eyebrow">SINU PROFIIL</p><h2>{user.displayName}</h2><span>@{user.username}</span></div>
      </div>
      <form className="profile-editor" onSubmit={saveProfile}>
        <label className="avatar-picker">
          Vaheta profiilipilti
          <input type="file" accept="image/*" onChange={(event) => {
            const file = event.target.files?.[0];
            if (file) prepareAvatar(file);
          }} />
        </label>
        {avatarUrl && <button type="button" className="text-button" onClick={() => setAvatarUrl(undefined)}>Eemalda pilt</button>}
        <label>
          Kuvanimi
          <input maxLength={60} value={displayName} onChange={(event) => setDisplayName(event.target.value)} />
        </label>
        <label>
          Bio
          <textarea rows={4} maxLength={300} value={bio} onChange={(event) => setBio(event.target.value)} placeholder="Kirjuta paar sõna endast…" />
        </label>
        <label>
          Joogieelistused <small>eralda komaga, kuni 8</small>
          <input value={preferences} onChange={(event) => setPreferences(event.target.value)} placeholder="IPA, kuiv vein, kokteilid" />
        </label>
        <button className="primary-button" disabled={busy || !displayName.trim()}>
          {busy ? "Salvestan…" : "Salvesta profiil"}
        </button>
      </form>
      {!!blockedUsers.length && (
        <div className="settings-card blocked-card">
          <h3>Blokeeritud kasutajad</h3>
          {blockedUsers.map((blocked) => (
            <div className="blocked-row" key={blocked.id}>
              <span>@{blocked.username}</span>
              <button onClick={() => unblock(blocked)}>Eemalda blokeering</button>
            </div>
          ))}
        </div>
      )}
      <div className="settings-card">
        <h3>Rakendus</h3>
        <button className="settings-row" onClick={onInstall}><span>Paigalda Sipster äpina</span><strong>→</strong></button>
        <button className="settings-row danger" onClick={onLogout}><span>Logi välja</span><strong>→</strong></button>
        <button className="settings-row danger" onClick={onDeleteAccount}><span>Kustuta konto ja andmed</span><strong>×</strong></button>
      </div>
    </div>
  );
}
