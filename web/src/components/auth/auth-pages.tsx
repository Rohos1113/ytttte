"use client";

import { useEffect, useState } from "react";
import { safeAuthNext } from "@/lib/safe-next";
import { getTranslation, useTranslation } from "@/lib/i18n";
import { LanguageSwitcher } from "@/components/ui/language-switcher";
import { ArrowLeft, Check, CircleAlert, Eye, EyeOff, Loader2, Lock, Mail, MailCheck, User } from "lucide-react";

export const AUTH_TOKEN_KEY = "vp-auth-token";
const A = "#2dd4bf";
const FONT = { fontFamily: "Rubik, sans-serif" } as const;

export type AuthUser = { id: number; email: string; username: string; name: string; role: string; email_verified: boolean; created_at: number; last_login?: number | null };

/** Серверные ошибки приходят по-русски; переводим известные тексты, остальные показываем как есть. */
function translateAuthError(raw: string): string {
  const msg = raw.trim();
  let m = msg.match(/^слишком много неудачных попыток, подождите (\d+) с$/i);
  if (m) return getTranslation("auth.error_too_many_attempts", { seconds: m[1] });
  m = msg.match(/^Повторный код можно запросить через (\d+) с$/i);
  if (m) return getTranslation("auth.error_resend_wait", { seconds: m[1] });
  m = msg.match(/^Неверный код\. Осталось попыток: (\d+)$/i);
  if (m) return getTranslation("auth.error_code_wrong", { left: m[1] });
  m = msg.match(/^пароль короче (\d+) символов/i);
  if (m) return getTranslation("auth.error_password_short", { min: m[1] });
  m = msg.match(/^пароль длиннее (\d+) символов/i);
  if (m) return getTranslation("auth.error_password_long", { max: m[1] });
  const normalized = msg.toLowerCase();
  if (normalized.startsWith("учётных записей в этой установке нет")) return getTranslation("auth.error_accounts_disabled");
  const exact: Record<string, string> = {
    "неверный адрес или пароль": "auth.error_invalid_credentials",
    "учётные записи отключены": "auth.error_accounts_disabled",
    "некорректный адрес электронной почты": "auth.error_invalid_email",
    "учётная запись с таким адресом уже зарегистрирована": "auth.error_email_taken",
    "не удалось отправить письмо с кодом. попробуйте позже.": "auth.error_send_failed",
    "введите код подтверждения": "auth.error_code_required",
    "код не найден или истёк срок его действия. запросите новый код.": "auth.error_code_expired",
    "превышено количество попыток. запросите новый код.": "auth.error_attempts_exceeded",
    "неверный код. попытки исчерпаны, запросите новый код.": "auth.error_code_wrong_final",
    "пароль не должен начинаться или заканчиваться пробелом": "auth.error_password_spaces",
    "этот пароль встречается в списках подбора первым": "auth.error_password_common",
    "в пароле меньше пяти разных символов": "auth.error_password_variety",
    "пользователь с таким адресом не найден": "auth.error_user_not_found",
    "нужен вход": "auth.error_auth_required",
    "текущий пароль не подошёл": "auth.error_invalid_credentials",
  };
  const key = exact[normalized];
  return key ? getTranslation(key) : msg;
}

export function getToken(): string | null {
  try { return localStorage.getItem(AUTH_TOKEN_KEY); } catch { return null; }
}
export function setToken(t: string | null) {
  // Cookie vp_session ставит сервер (HttpOnly, SameSite=Lax) — из JS её не трогаем,
  // иначе можно случайно перетереть/удалить серверную сессию. localStorage остаётся
  // только fallback'ом для Bearer-запросов, если сервер вернул токен.
  try {
    if (t) localStorage.setItem(AUTH_TOKEN_KEY, t);
    else localStorage.removeItem(AUTH_TOKEN_KEY);
  } catch {}
}
export async function authApi<T = any>(path: string, body?: unknown, method?: string): Promise<T> {
  const t = getToken();
  const r = await fetch(`/api/auth${path}`, {
    method: method ?? (body !== undefined ? "POST" : "GET"),
    // same-origin: браузер обязан отправлять/принимать HttpOnly cookie сессии.
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", ...(t ? { Authorization: `Bearer ${t}` } : {}) },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  let data: any = null;
  try { data = await r.json(); } catch {}
  if (!r.ok) {
    const d = data?.detail;
    throw new Error(typeof d === "string" ? translateAuthError(d) : Array.isArray(d) ? getTranslation("auth.error_fields") : getTranslation("auth.error_status", { status: r.status }));
  }
  return data as T;
}
export async function logout() {
  try { await authApi("/logout", {}); } catch {}
  setToken(null);
  setStoredUser(null);
}

const AUTH_USER_KEY = "vp-auth-user";
export function setStoredUser(u: AuthUser | null) {
  try {
    if (u) localStorage.setItem(AUTH_USER_KEY, JSON.stringify(u));
    else localStorage.removeItem(AUTH_USER_KEY);
  } catch {}
}
function getStoredUser(): AuthUser | null {
  try {
    const raw = localStorage.getItem(AUTH_USER_KEY);
    return raw ? (JSON.parse(raw) as AuthUser) : null;
  } catch { return null; }
}

/** Кто вошёл. В этом бэкенде ручки «кто я» нет: почту и роль кладём при входе,
 *  а живость сессии проверяем пробой продуктовой ручки. */
export function useAuthUser() {
  const [user, setUser] = useState<AuthUser | null>(null);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let alive = true;
    const fallbackFromMe = async () => {
      // Вход через Google ставит только HttpOnly-cookie: в localStorage
      // пользователя ещё нет. Восстанавливаем его из /api/me, иначе профиль
      // покажет «вы не вошли» при живой сессии.
      const r = await fetch("/api/me", { credentials: "same-origin" });
      if (!r.ok) return null;
      const me = await r.json() as { email?: string; display_name?: string; role?: string };
      const email = (me.email || "").trim();
      if (!email) return null;
      const username = email.split("@")[0];
      const u: AuthUser = {
        id: 0,
        email,
        username,
        name: (me.display_name || "").trim() || username,
        role: me.role || "member",
        email_verified: true,
        created_at: Date.now(),
      };
      setStoredUser(u);
      return u;
    };
    fetch("/api/projects", { credentials: "same-origin" })
      .then(async (r) => {
        if (!r.ok) { if (alive) setUser(null); return; }
        const stored = getStoredUser();
        const u = stored || await fallbackFromMe();
        if (alive) setUser(u);
      })
      .catch(() => { if (alive) setUser(null); })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, []);
  return { user, loading, setUser };
}

/* ---------- validation ---------- */
const EMAIL_RE = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;
const USER_RE = /^[a-zA-Z0-9_.-]{3,32}$/;
function pwScore(p: string) {
  let s = 0;
  if (p.length >= 8) s++;
  if (p.length >= 12) s++;
  if (/[a-zа-я]/.test(p) && /[A-ZА-Я]/.test(p)) s++;
  if (/\d/.test(p)) s++;
  if (/[^A-Za-zА-Яа-я0-9]/.test(p)) s++;
  return Math.min(4, s);
}
function pwValid(p: string) { return p.length >= 8 && /[A-Za-zА-Яа-я]/.test(p) && /\d/.test(p); }

/* ---------- UI ---------- */
/** Кадры на странице входа: первый — широкий (на всю ширину колонки), остальные — квадратные. */
const SHELL_SHOTS: { src: string; altKey: string; wide?: boolean }[] = [
  { src: "/login/knight.webp", altKey: "auth.shot_knight", wide: true },
  { src: "/login/origami-birds.webp", altKey: "auth.shot_origami" },
  { src: "/login/penthouse-bedroom.webp", altKey: "auth.shot_penthouse" },
  { src: "/login/soldiers-defeated.webp", altKey: "auth.shot_soldiers" },
  { src: "/login/astronaut-planet.webp", altKey: "auth.shot_astronaut" },
];

function Shell({ title, sub, children, foot }: { title: string; sub?: string; children: React.ReactNode; foot?: React.ReactNode }) {
  const { t } = useTranslation();
  return (
    <div className="relative min-h-screen w-full bg-[#070909] text-white" style={FONT}>
      <style>{`@keyframes viaIn{from{opacity:0;transform:translateY(14px)}to{opacity:1;transform:none}}@keyframes viaGlow{0%,100%{opacity:.35}50%{opacity:.6}}.via-in{animation:viaIn .45s cubic-bezier(.2,.8,.2,1) both}`}</style>
      <div className="absolute right-4 top-4 z-20 flex items-center gap-2 sm:right-6 sm:top-6">
        <LanguageSwitcher variant="compact" />
      </div>
      <div className="grid min-h-screen lg:grid-cols-[1.05fr_1fr]">
        <aside className="relative hidden overflow-hidden lg:block">
          <div className="absolute inset-0" style={{ background: `radial-gradient(60% 50% at 30% 30%, ${A}22, transparent 70%), radial-gradient(50% 40% at 80% 90%, ${A}14, transparent 70%)`, animation: "viaGlow 6s ease-in-out infinite" }} />
          <div className="relative flex h-full flex-col p-12">
            <a href="/home" className="inline-flex items-center">
              <img src="/via-logo.png" alt="VIA" className="h-9 w-auto select-none" draggable={false} />
            </a>
            <div className="mt-8 mb-8">
              <h2 className="text-[40px] font-semibold leading-[1.1]">{t("auth.aside_title_1")}<br /><span style={{ color: A }}>{t("auth.aside_title_2")}</span></h2>
              <p className="mt-4 max-w-md text-[17px] text-zinc-400">{t("auth.aside_sub")}</p>
            </div>
            <div className="mt-auto grid grid-cols-2 gap-3">
              {SHELL_SHOTS.map((shot) => (
                <div
                  key={shot.src}
                  className={`overflow-hidden rounded-[16px] border border-white/10 bg-black/20 ${shot.wide ? "col-span-2 aspect-[16/7]" : "aspect-[4/3]"}`}
                >
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img src={shot.src} alt={t(shot.altKey)} className="h-full w-full object-cover" />
                </div>
              ))}
            </div>
          </div>
        </aside>
        <main className="flex items-center justify-center px-6 py-12">
          <div className="via-in w-full max-w-[460px]">
            <a href="/home" className="mb-8 inline-flex items-center lg:hidden">
              <img src="/via-logo.png" alt="VIA" className="h-8 w-auto select-none" draggable={false} />
            </a>
            <h1 className="text-[36px] font-semibold leading-tight">{title}</h1>
            {sub ? <p className="mt-2 text-[17px] text-zinc-400">{sub}</p> : null}
            <div className="mt-8">{children}</div>
            {foot ? <div className="mt-8 text-[16px] text-zinc-400">{foot}</div> : null}
          </div>
        </main>
      </div>
    </div>
  );
}

function Field({ label, icon, value, onChange, type = "text", error, ok, placeholder, autoComplete, name, reveal, hint }: {
  label: string; icon: React.ReactNode; value: string; onChange: (v: string) => void; type?: string; error?: string | null; ok?: boolean;
  placeholder?: string; autoComplete?: string; name: string; reveal?: boolean; hint?: React.ReactNode;
}) {
  const { t } = useTranslation();
  const [show, setShow] = useState(false);
  const inputType = reveal ? (show ? "text" : "password") : type;
  const border = error ? "border-red-500/60" : ok ? "border-teal-400/40" : "border-white/10 focus-within:border-teal-400/50";
  return (
    <label className="mb-5 block">
      <span className="mb-2 block text-[15px] text-zinc-300">{label}</span>
      <span className={`flex h-[56px] items-center gap-3 rounded-[14px] border bg-white/[0.03] px-4 transition-colors duration-200 ${border}`}>
        <span className="text-zinc-500">{icon}</span>
        <input name={name} type={inputType} value={value} placeholder={placeholder} autoComplete={autoComplete} onChange={(e) => onChange(e.target.value)}
          className="h-full min-w-0 flex-1 bg-transparent text-[17px] text-white outline-none placeholder:text-zinc-600" />
        {ok && !error ? <Check className="h-5 w-5" style={{ color: A }} /> : null}
        {reveal ? (
          <button type="button" aria-label={show ? t("auth.hide_password") : t("auth.show_password")} onClick={() => setShow((s) => !s)} className="text-zinc-500 transition-colors hover:text-zinc-200">
            {show ? <EyeOff className="h-5 w-5" /> : <Eye className="h-5 w-5" />}
          </button>
        ) : null}
      </span>
      {error ? <span className="mt-1.5 flex items-center gap-1.5 text-[14px] text-red-400"><CircleAlert className="h-4 w-4" />{error}</span> : hint ? <span className="mt-1.5 block text-[14px] text-zinc-500">{hint}</span> : null}
    </label>
  );
}

function Strength({ pw }: { pw: string }) {
  const { t } = useTranslation();
  const s = pwScore(pw);
  const labels = [t("auth.strength_0"), t("auth.strength_1"), t("auth.strength_2"), t("auth.strength_3"), t("auth.strength_4")];
  const colors = ["#ef4444", "#f97316", "#eab308", "#5eead4", A];
  if (!pw) return null;
  return (
    <div className="-mt-3 mb-5">
      <div className="flex gap-1.5">{[0, 1, 2, 3].map((i) => <div key={i} className="h-1.5 flex-1 rounded-full transition-all duration-300" style={{ background: i < Math.max(1, s) ? colors[s] : "rgba(255,255,255,.08)" }} />)}</div>
      <div className="mt-1.5 text-[14px]" style={{ color: colors[s] }}>{t("auth.strength_prefix", { label: labels[s] })}</div>
    </div>
  );
}

function Submit({ loading, children, disabled }: { loading?: boolean; children: React.ReactNode; disabled?: boolean }) {
  return (
    <button type="submit" disabled={loading || disabled}
      className="flex h-[56px] w-full items-center justify-center gap-2 rounded-[14px] border text-[17px] font-medium transition-all duration-200 disabled:cursor-not-allowed disabled:opacity-50"
      style={{ borderColor: A + "55", background: A + "1f", color: "#ccfbf1" }}>
      {loading ? <Loader2 className="h-5 w-5 animate-spin" /> : null}{children}
    </button>
  );
}
function Alert({ kind, children }: { kind: "error" | "ok" | "dev"; children: React.ReactNode }) {
  const st = kind === "error" ? "border-red-500/30 bg-red-500/[0.08] text-red-300" : kind === "ok" ? "border-teal-400/30 bg-teal-400/[0.07] text-teal-200" : "border-amber-400/25 bg-amber-400/[0.06] text-amber-200";
  return <div className={`via-in mb-5 rounded-[14px] border px-4 py-3 text-[15px] leading-relaxed break-words ${st}`}>{children}</div>;
}
const L = ({ href, children }: { href: string; children: React.ReactNode }) => <a href={href} className="transition-colors hover:underline" style={{ color: A }}>{children}</a>;

/* ---------- Google OAuth ---------- */
const OAUTH_ERROR_KEYS: Record<string, string> = {
  google_unavailable: "auth.oauth_error_google_unavailable",
  google_denied: "auth.oauth_error_google_denied",
  google_state: "auth.oauth_error_google_state",
  google_email_unverified: "auth.oauth_error_google_email_unverified",
  google_disabled: "auth.oauth_error_google_disabled",
  google_failed: "auth.oauth_error_google_failed",
};

function oauthErrorFromLocation(): string | null {
  if (typeof window === "undefined") return null;
  const code = new URLSearchParams(location.search).get("oauth_error");
  if (!code) return null;
  return getTranslation(OAUTH_ERROR_KEYS[code] ?? "auth.oauth_error_google_failed");
}

function GoogleIcon() {
  return (
    <svg width="20" height="20" viewBox="0 0 48 48" aria-hidden="true">
      <path fill="#FFC107" d="M43.6 20.5H42V20H24v8h11.3C33.7 32.7 29.3 36 24 36c-6.6 0-12-5.4-12-12s5.4-12 12-12c3.1 0 5.9 1.2 8 3.1l5.7-5.7C34.1 6.1 29.3 4 24 4 12.9 4 4 12.9 4 24s8.9 20 20 20 20-8.9 20-20c0-1.3-.1-2.4-.4-3.5z" />
      <path fill="#FF3D00" d="M6.3 14.7l6.6 4.8C14.7 15.1 19 12 24 12c3.1 0 5.9 1.2 8 3.1l5.7-5.7C34.1 6.1 29.3 4 24 4 16.3 4 9.7 8.3 6.3 14.7z" />
      <path fill="#4CAF50" d="M24 44c5.2 0 10-2 13.6-5.2l-6.3-5.3C29.3 35.1 26.8 36 24 36c-5.3 0-9.7-3.3-11.3-8l-6.5 5C9.6 39.6 16.2 44 24 44z" />
      <path fill="#1976D2" d="M43.6 20.5H42V20H24v8h11.3c-.8 2.2-2.2 4.1-4 5.5l6.3 5.3C37.3 39.1 44 34 44 24c0-1.3-.1-2.4-.4-3.5z" />
    </svg>
  );
}

/** Кнопка Google появляется только когда сервер сообщил, что ключи заданы. */
function GoogleAuth({ intent, next, label }: { intent: "login" | "register"; next: string; label: string }) {
  const { t } = useTranslation();
  const [enabled, setEnabled] = useState(false);
  useEffect(() => {
    let alive = true;
    fetch("/api/auth/status", { credentials: "same-origin" })
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => { if (alive) setEnabled(!!d?.google_oauth); })
      .catch(() => {});
    return () => { alive = false; };
  }, []);
  if (!enabled) return null;
  const query = new URLSearchParams({ intent, next });
  return (
    <>
      <a
        href={`/api/auth/google/start?${query.toString()}`}
        data-testid={`google-auth-${intent}`}
        className="flex h-[56px] w-full items-center justify-center gap-3 rounded-[14px] border border-white/15 bg-white text-[17px] font-medium text-[#1f1f1f] transition-colors duration-200 hover:bg-zinc-100"
      >
        <GoogleIcon />{label}
      </a>
      <div className="my-5 flex items-center gap-3 text-[14px] text-zinc-500">
        <span className="h-px flex-1 bg-white/10" />{t("auth.or")}<span className="h-px flex-1 bg-white/10" />
      </div>
    </>
  );
}

/* ---------- pages ---------- */
export function LoginPage() {
  const { t } = useTranslation();
  const [login, setLogin] = useState(""); const [pw, setPw] = useState("");
  const [err, setErr] = useState<string | null>(null); const [loading, setLoading] = useState(false); const [ok, setOk] = useState(false);
  const [oauthErr, setOauthErr] = useState<string | null>(null);
  const [touched, setTouched] = useState(false);
  useEffect(() => { setOauthErr(oauthErrorFromLocation()); }, []);
  const next = typeof window !== "undefined"
    ? safeAuthNext(new URLSearchParams(location.search).get("next"), "/")
    : "/";
  const reset = typeof window !== "undefined" && new URLSearchParams(location.search).get("reset") === "1";
  async function submit(e: React.FormEvent) {
    e.preventDefault(); setTouched(true); setErr(null);
    if (!login.trim() || !pw) return;
    setLoading(true);
    try {
      // Контракт этого бэкенда: адрес и пароль (email + password), в ответ — сессия.
      const r = await authApi<{ token?: string | null; email?: string; role?: string }>("/login", { email: login.trim(), password: pw });
      setToken(r.token ?? null);
      const mail = r.email ?? login.trim();
      setStoredUser({ id: 0, email: mail, username: mail.split("@")[0], name: "", role: r.role ?? "member", email_verified: true, created_at: Date.now() });
      setOk(true); setTimeout(() => { location.href = next; }, 700);
    } catch (e: any) { setErr(e.message); } finally { setLoading(false); }
  }
  return (
    <Shell title={t("auth.login_title")} sub={t("auth.login_sub")} foot={<>{t("auth.no_account")} <L href="/register">{t("auth.register_link")}</L></>}>
      <form onSubmit={submit} noValidate>
        {oauthErr ? <Alert kind="error">{oauthErr}</Alert> : null}
        {reset ? <Alert kind="ok">{t("auth.login_reset_done")}</Alert> : null}
        {err ? <Alert kind="error">{err}</Alert> : null}
        {ok ? <Alert kind="ok">{t("auth.login_ok")}</Alert> : null}
        <GoogleAuth intent="login" next={next} label={t("auth.google_continue")} />
        <Field name="login" label={t("auth.email")} icon={<Mail className="h-5 w-5" />} value={login} onChange={setLogin} type="email" autoComplete="username" placeholder="you@mail.com" error={touched && !login.trim() ? t("auth.enter_email") : null} />
        <Field name="password" label={t("auth.password")} icon={<Lock className="h-5 w-5" />} value={pw} onChange={setPw} reveal autoComplete="current-password" placeholder="••••••••" error={touched && !pw ? t("auth.enter_password") : null} />
        <div className="-mt-2 mb-6 text-right text-[15px]"><L href="/forgot-password">{t("auth.login_forgot")}</L></div>
        <Submit loading={loading}>{t("auth.login_submit")}</Submit>
        <a href="/home" className="mt-4 flex h-[52px] items-center justify-center gap-2 rounded-[14px] border border-white/10 text-[16px] text-zinc-400 transition-colors hover:text-zinc-200"><ArrowLeft className="h-4 w-4" />{t("auth.to_home")}</a>
      </form>
    </Shell>
  );
}

export function RegisterPage() {
  const { t } = useTranslation();
  const [f, setF] = useState({ name: "", email: "", password: "", confirm: "", code: "" });
  const [agree, setAgree] = useState(false);
  const [step, setStep] = useState<"form" | "code">("form");
  const [sentTo, setSentTo] = useState("");
  const [touched, setTouched] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [oauthErr, setOauthErr] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  useEffect(() => { setOauthErr(oauthErrorFromLocation()); }, []);
  const next = typeof window !== "undefined"
    ? safeAuthNext(new URLSearchParams(location.search).get("next"), "/")
    : "/";
  const set = (k: keyof typeof f) => (v: string) => setF((p) => ({ ...p, [k]: v }));
  const e = {
    email: !f.email ? t("auth.enter_email") : !EMAIL_RE.test(f.email) ? t("auth.invalid_email") : null,
    password: !f.password ? t("auth.password_create") : !pwValid(f.password) ? t("auth.password_rules") : null,
    confirm: f.confirm !== f.password || !f.confirm ? t("auth.passwords_mismatch") : null,
    agree: !agree ? t("auth.agree_error") : null,
  };
  const show = (k: keyof typeof e, v: string) => (touched || v ? e[k] : null);
  async function sendCode(ev: React.FormEvent) {
    ev.preventDefault(); setTouched(true); setErr(null); setMsg(null);
    if (Object.values(e).some(Boolean)) return;
    setLoading(true);
    try {
      // Здесь регистрация двухшаговая: сначала код на почту, потом подтверждение.
      await authApi("/register/send-code", { email: f.email.trim(), password: f.password, display_name: f.name.trim() });
      setSentTo(f.email.trim());
      setStep("code");
      setMsg(t("auth.code_sent", { email: f.email.trim() }));
    } catch (x: any) { setErr(x.message); } finally { setLoading(false); }
  }
  async function confirm(ev: React.FormEvent) {
    ev.preventDefault(); setErr(null);
    if (f.code.trim().length < 4) { setErr(t("auth.enter_code")); return; }
    setLoading(true);
    try {
      const r = await authApi<{ token?: string | null; email?: string; role?: string }>("/register/confirm", {
        email: sentTo,
        code: f.code.trim(),
        password: f.password,
        display_name: f.name.trim(),
      });
      setToken(r.token ?? null);
      const mail = r.email ?? sentTo;
      setStoredUser({ id: 0, email: mail, username: mail.split("@")[0], name: f.name.trim(), role: r.role ?? "member", email_verified: true, created_at: Date.now() });
      location.href = "/";
    } catch (x: any) { setErr(x.message); } finally { setLoading(false); }
  }
  return (
    <Shell title={t("auth.register_title")} sub={t("auth.register_sub")} foot={<>{t("auth.have_account")} <L href="/login">{t("auth.login_link")}</L></>}>
      {step === "form" ? (
        <form onSubmit={sendCode} noValidate>
          {oauthErr ? <Alert kind="error">{oauthErr}</Alert> : null}
          {err ? <Alert kind="error">{err}</Alert> : null}
          <GoogleAuth intent="register" next={next} label={t("auth.google_register")} />
          <Field name="name" label={t("auth.name_label")} icon={<User className="h-5 w-5" />} value={f.name} onChange={set("name")} autoComplete="name" placeholder={t("auth.name_placeholder")} />
          <Field name="email" label={t("auth.email")} icon={<Mail className="h-5 w-5" />} value={f.email} onChange={set("email")} type="email" autoComplete="email" placeholder="you@mail.com" error={show("email", f.email)} ok={!e.email} />
          <Field name="password" label={t("auth.password")} icon={<Lock className="h-5 w-5" />} value={f.password} onChange={set("password")} reveal autoComplete="new-password" placeholder={t("auth.password_placeholder")} error={show("password", f.password)} />
          <Strength pw={f.password} />
          <Field name="confirm" label={t("auth.password_confirm")} icon={<Lock className="h-5 w-5" />} value={f.confirm} onChange={set("confirm")} reveal autoComplete="new-password" error={show("confirm", f.confirm)} ok={!e.confirm} />
          <label className="mb-6 flex cursor-pointer items-start gap-3 text-[15px] text-zinc-400">
            <input type="checkbox" name="agree" checked={agree} onChange={(x) => setAgree(x.target.checked)} className="mt-1 h-4 w-4 accent-teal-400" />
            <span>{t("auth.agree_text")}{touched && e.agree ? <span className="block text-red-400">{e.agree}</span> : null}</span>
          </label>
          <Submit loading={loading}>{t("auth.get_code")}</Submit>
        </form>
      ) : (
        <form onSubmit={confirm} noValidate>
          {msg ? <Alert kind="ok">{msg}</Alert> : null}
          {err ? <Alert kind="error">{err}</Alert> : null}
          <Field name="code" label={t("auth.code_label")} icon={<MailCheck className="h-5 w-5" />} value={f.code} onChange={set("code")} autoComplete="one-time-code" placeholder="123456" />
          <Submit loading={loading}>{t("auth.register_submit")}</Submit>
          <button type="button" onClick={() => { setStep("form"); setMsg(null); setErr(null); }} className="mt-4 h-[52px] w-full rounded-[14px] border border-white/10 text-[16px] text-zinc-400 transition-colors hover:text-zinc-200">{t("auth.change_data")}</button>
        </form>
      )}
    </Shell>
  );
}

export function VerifyEmailPage() {
  const { t } = useTranslation();
  // В этом бэкенде почта подтверждается кодом прямо в регистрации — отдельного шага нет.
  return (
    <Shell title={t("auth.verify_title")} sub={t("auth.verify_sub")} foot={<><L href="/login">{t("auth.to_login")}</L></>}>
      <a href="/login" className="flex h-[56px] items-center justify-center rounded-[14px] border text-[17px] font-medium" style={{ borderColor: A + "55", background: A + "1f", color: "#ccfbf1" }}>{t("auth.login_button")}</a>
    </Shell>
  );
}

export function ForgotPasswordPage() {
  const { t } = useTranslation();
  const [email, setEmail] = useState("");
  const [code, setCode] = useState("");
  const [pw, setPw] = useState("");
  const [step, setStep] = useState<"email" | "code">("email");
  const [touched, setTouched] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const bad = !email ? t("auth.enter_email") : !EMAIL_RE.test(email) ? t("auth.invalid_email") : null;
  async function sendCode(ev: React.FormEvent) {
    ev.preventDefault(); setTouched(true); setErr(null); setMsg(null);
    if (bad) return;
    setLoading(true);
    try {
      await authApi("/reset-password/send-code", { email: email.trim() });
      setStep("code");
      setMsg(t("auth.forgot_sent", { email: email.trim() }));
    } catch (x: any) { setErr(x.message); } finally { setLoading(false); }
  }
  async function confirm(ev: React.FormEvent) {
    ev.preventDefault(); setErr(null);
    if (code.trim().length < 4) { setErr(t("auth.enter_code")); return; }
    if (!pwValid(pw)) { setErr(t("auth.password_min_hint")); return; }
    setLoading(true);
    try {
      await authApi("/reset-password/confirm", { email: email.trim(), code: code.trim(), new_password: pw });
      location.href = "/login?reset=1";
    } catch (x: any) { setErr(x.message); } finally { setLoading(false); }
  }
  return (
    <Shell title={t("auth.forgot_title")} sub={step === "email" ? t("auth.forgot_sub_email") : t("auth.forgot_sub_code")} foot={<><L href="/login">{t("auth.back_login")}</L></>}>
      {step === "email" ? (
        <form onSubmit={sendCode} noValidate>
          {err ? <Alert kind="error">{err}</Alert> : null}
          <Field name="email" label={t("auth.email")} icon={<Mail className="h-5 w-5" />} value={email} onChange={setEmail} type="email" autoComplete="email" placeholder="you@mail.com" error={touched ? bad : null} />
          <Submit loading={loading}>{t("auth.get_code_short")}</Submit>
        </form>
      ) : (
        <form onSubmit={confirm} noValidate>
          {msg ? <Alert kind="ok">{msg}</Alert> : null}
          {err ? <Alert kind="error">{err}</Alert> : null}
          <Field name="code" label={t("auth.code_label")} icon={<MailCheck className="h-5 w-5" />} value={code} onChange={setCode} autoComplete="one-time-code" placeholder="123456" />
          <Field name="password" label={t("auth.new_password")} icon={<Lock className="h-5 w-5" />} value={pw} onChange={setPw} reveal autoComplete="new-password" placeholder={t("auth.password_placeholder")} />
          <Strength pw={pw} />
          <Submit loading={loading}>{t("auth.change_password")}</Submit>
        </form>
      )}
    </Shell>
  );
}

export function ResetPasswordPage() {
  // Сброс пароля идёт кодом из письма — это та же страница, что и «забыли пароль».
  return <ForgotPasswordPage />;
}
