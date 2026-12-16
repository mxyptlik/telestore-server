import { create } from 'zustand';

export type ThemePreference = 'light' | 'dark' | 'system';

type UiStore = {
  sidebarOpen: boolean;
  theme: ThemePreference;
  reducedMotion: boolean;
  setSidebarOpen: (isOpen: boolean) => void;
  toggleSidebar: () => void;
  setTheme: (theme: ThemePreference) => void;
  setReducedMotion: (enabled: boolean) => void;
};

function readPreferences(): { theme: ThemePreference; reducedMotion: boolean } {
  try {
    const value = JSON.parse(localStorage.getItem('telestore:ui-preferences') || '{}');
    return { theme: ['light', 'dark', 'system'].includes(value.theme) ? value.theme : 'light', reducedMotion: value.reducedMotion === true };
  } catch { return { theme: 'light', reducedMotion: false }; }
}
function savePreferences(values: { theme: ThemePreference; reducedMotion: boolean }) {
  try { localStorage.setItem('telestore:ui-preferences', JSON.stringify(values)); } catch { /* Preferences still work for this session. */ }
}

export const useUiStore = create<UiStore>((set, get) => ({
  sidebarOpen: false,
  ...readPreferences(),
  setSidebarOpen: sidebarOpen => set({ sidebarOpen }),
  toggleSidebar: () => set(state => ({ sidebarOpen: !state.sidebarOpen })),
  setTheme: theme => { set({ theme }); savePreferences({ theme, reducedMotion: get().reducedMotion }); },
  setReducedMotion: reducedMotion => { set({ reducedMotion }); savePreferences({ theme: get().theme, reducedMotion }); }
}));
