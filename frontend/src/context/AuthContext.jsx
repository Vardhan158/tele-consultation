import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { authApi, clearClientApiCache, patientApi } from "../lib/api";

const AuthContext = createContext({
  authenticated: false,
  checkingAuth: true,
  user: null,
  refreshUser: async () => null,
  updateUser: () => {},
  signOut: async () => {},
});

export function AuthProvider({ children }) {
  const [authenticated, setAuthenticated] = useState(false);
  const [checkingAuth, setCheckingAuth] = useState(true);
  const [user, setUser] = useState(null);
  const refreshPromiseRef = useRef(null);

  const refreshUser = useCallback(async () => {
    if (refreshPromiseRef.current) {
      return refreshPromiseRef.current;
    }

    const promise = (async () => {
      try {
        const result = await authApi.me();
        if (result?.authenticated) {
          let userState = { ...result };
          if (result.role === "patient") {
            try {
              const profile = await patientApi.getProfile();
              if (profile) {
                userState = {
                  ...userState,
                  ...profile,
                  avatar_url: profile.avatar_url || result.avatar_url,
                  full_name: profile.full_name || result.full_name,
                };
              }
            } catch {
              // fallback to authApi.me result
            }
          }
          setAuthenticated(true);
          setUser(userState);
          return userState;
        }
        clearClientApiCache();
        setAuthenticated(false);
        setUser(null);
        return null;
      } catch {
        setAuthenticated(false);
        setUser(null);
        return null;
      } finally {
        setCheckingAuth(false);
        refreshPromiseRef.current = null;
      }
    })();

    refreshPromiseRef.current = promise;
    return promise;
  }, []);

  useEffect(() => {
    refreshUser();
  }, [refreshUser]);

  const updateUser = useCallback((updates) => {
    setUser((prev) => (prev ? { ...prev, ...updates } : prev));
  }, []);

  const signOut = useCallback(async () => {
    clearClientApiCache();
    await authApi.logout().catch(() => {});
    clearClientApiCache();
    setAuthenticated(false);
    setUser(null);
  }, []);

  const value = useMemo(
    () => ({
      authenticated,
      checkingAuth,
      user,
      refreshUser,
      updateUser,
      signOut,
    }),
    [authenticated, checkingAuth, user, refreshUser, updateUser, signOut],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  return useContext(AuthContext);
}
