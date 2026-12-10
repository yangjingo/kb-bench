import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { adminApi, type AdminUser } from "../api/auth";

interface AuthContextValue {
  user: AdminUser | null;
  checking: boolean;
  login: (username: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  invalidate: () => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function useAuth() {
  const value = useContext(AuthContext);
  if (!value) throw new Error("AuthProvider is required");
  return value;
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<AdminUser | null>(null);
  const [checking, setChecking] = useState(true);
  const version = useRef(0);
  const invalidate = useCallback(() => {
    version.current++;
    setUser(null);
  }, []);

  useEffect(() => {
    let lastCheck = 0;
    const refresh = () => {
      const now = Date.now();
      if (document.visibilityState !== "visible" || now - lastCheck < 1500) return;
      lastCheck = now;
      const requested = ++version.current;
      adminApi.session().then(({ user }) => {
        if (version.current === requested) setUser((current) => (
          current?.username === user?.username && current?.tenant === user?.tenant ? current : user
        ));
      })
        .catch(() => { if (version.current === requested) setUser(null); })
        .finally(() => { if (version.current === requested) setChecking(false); });
    };
    refresh();
    window.addEventListener("focus", refresh);
    document.addEventListener("visibilitychange", refresh);
    const timer = window.setInterval(refresh, 60_000);
    return () => {
      version.current++;
      window.removeEventListener("focus", refresh);
      document.removeEventListener("visibilitychange", refresh);
      window.clearInterval(timer);
    };
  }, []);

  return (
    <AuthContext.Provider value={{
      user, checking,
      login: async (username, password) => {
        const authenticated = await adminApi.login(username, password);
        version.current++;
        setUser(authenticated.user);
      },
      logout: async () => { await adminApi.logout(); invalidate(); },
      invalidate,
    }}>
      {children}
    </AuthContext.Provider>
  );
}
