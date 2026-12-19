import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";
import { api, SESSION_EXPIRED, silentRefresh, tokenStore, type OtpTarget, type User } from "./api";
import AuthModal from "./pages/Auth";

type AuthCtx = {
  user: User | null;
  loading: boolean;
  /** Open the "Get Started" modal; after a successful sign-in go to `after` (if given). */
  openSignIn: (after?: string) => void;
  loginWithPassword: (email: string, password: string, captchaToken?: string) => Promise<void>;
  signupWithPassword: (email: string, password: string) => Promise<void>;
  loginWithOtp: (target: OtpTarget, code: string) => Promise<void>;
  loginWithGoogle: (credential: string) => Promise<void>;
  logout: () => void;
};

const Ctx = createContext<AuthCtx>(null!);
export const useAuth = () => useContext(Ctx);

export function AuthProvider({ children }: { children: ReactNode }) {
  const nav = useNavigate();
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(tokenStore.maybeSignedIn());
  const [modal, setModal] = useState<{ after?: string } | null>(null);

  // Opening the site: if this browser signed in before, the refresh cookie gives a new access token (kept in memory).
  useEffect(() => {
    if (!tokenStore.maybeSignedIn()) return;
    silentRefresh()
      .then((token) => (token ? api.me() : null))
      .then((u) => setUser(u))
      .catch(() => { /* offline or server down: stay signed out for now; the cookie is untouched */ })
      .finally(() => setLoading(false));
  }, []);

  // Any 401 from the API client means the token died: drop the session.
  useEffect(() => {
    const onExpired = () => setUser(null);
    window.addEventListener(SESSION_EXPIRED, onExpired);
    return () => window.removeEventListener(SESSION_EXPIRED, onExpired);
  }, []);

  const finish = useCallback(async (token: string) => {
    tokenStore.set(token);
    setUser(await api.me());
    const after = modal?.after;
    setModal(null);
    const to = safeInternalPath(after);
    if (to) nav(to, { replace: true });
  }, [modal, nav]);

  const loginWithPassword = useCallback(async (email: string, password: string, captchaToken?: string) => {
    await finish((await api.login(email, password, captchaToken)).access_token);
  }, [finish]);

  const signupWithPassword = useCallback(async (email: string, password: string) => {
    await api.signup(email, password);
    await loginWithPassword(email, password);
  }, [loginWithPassword]);

  const loginWithOtp = useCallback(async (target: OtpTarget, code: string) => {
    await finish((await api.otpVerify(target, code)).access_token);
  }, [finish]);

  const loginWithGoogle = useCallback(async (credential: string) => {
    await finish((await api.google(credential)).access_token);
  }, [finish]);

  const logout = useCallback(() => {
    // Tell the server first, so a copy of the token stops working too; never let a failure block signing out.
    api.logout().catch(() => {}).finally(() => { tokenStore.clear(); setUser(null); });
    setUser(null);
  }, []);
  const openSignIn = useCallback((after?: string) => setModal({ after }), []);

  return (
    <Ctx.Provider value={{ user, loading, openSignIn, loginWithPassword, signupWithPassword, loginWithOtp, loginWithGoogle, logout }}>
      {children}
      {modal && <AuthModal onClose={() => setModal(null)} />}
    </Ctx.Provider>
  );
}

/** Only ever go back to a page on THIS site after signing in: "/bookings" yes; "//evil.com", "/\\evil.com",
 *  "https://evil.com" no (an "open redirect" would let a link send people to a look-alike site). */
export function safeInternalPath(path: string | undefined | null): string | null {
  if (!path || !path.startsWith("/") || path.startsWith("//") || path.includes("\\") || /[\u0000-\u001f]/.test(path)) return null;
  return path;
}
