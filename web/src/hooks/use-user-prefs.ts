"use client";

import { useCallback, useSyncExternalStore } from "react";

import {
  DEFAULT_PREFS,
  getPrefsSnapshot,
  subscribeUserPrefs,
  updateUserPrefs,
  type UserPrefs,
} from "@/lib/user-prefs";

const subscribe = (onChange: () => void) => subscribeUserPrefs(onChange);
const getSnapshot = () => getPrefsSnapshot();
// На сервере/при гидратации — дефолт (ru), совпадающий со статическим HTML;
// после гидратации useSyncExternalStore перечитает localStorage и перерисует дерево.
const getServerSnapshot = () => DEFAULT_PREFS;

/**
 * Общий хук пользовательских настроек (`theme`, `lang`, `fontScale`).
 * `setPrefs` мержит патч в `vp-user-prefs`, не теряя остальные поля.
 */
export function useUserPrefs(): {
  prefs: UserPrefs;
  setPrefs: (patch: Partial<UserPrefs>) => void;
} {
  const prefs = useSyncExternalStore(subscribe, getSnapshot, getServerSnapshot);
  const setPrefs = useCallback((patch: Partial<UserPrefs>) => {
    updateUserPrefs(patch);
  }, []);
  return { prefs, setPrefs };
}
