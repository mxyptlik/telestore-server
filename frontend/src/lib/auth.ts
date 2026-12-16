import { createContext, useContext } from 'react';
import type { Dispatch, SetStateAction } from 'react';

export type UserSession = import('./types').SessionUser | null;

export type AuthContextValue = {
  user: UserSession;
  setUser: Dispatch<SetStateAction<UserSession>>;
  refreshSession: () => Promise<unknown>;
};

export type ToastLevel = 'success' | 'error' | 'info';

export type ToastContextValue = {
  addToast: (message: string, level?: ToastLevel) => void;
};

export const AuthContext = createContext<AuthContextValue | null>(null);

export function useAuth() {
  const value = useContext(AuthContext);
  if (!value) {
    throw new Error('useAuth must be used within AuthContext.Provider');
  }
  return value;
}

export const ToastContext = createContext<ToastContextValue | null>(null);

export function useToast() {
  const value = useContext(ToastContext);
  if (!value) {
    throw new Error('useToast must be used within ToastContext.Provider');
  }
  return value;
}
