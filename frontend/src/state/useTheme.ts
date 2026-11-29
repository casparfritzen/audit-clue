/** Persists the workbench theme and applies its semantic tokens before paint. */
import { useCallback, useLayoutEffect, useState } from "react";

export type Theme = "dark" | "light";

const THEME_KEY = "acw-theme";

/** Reads the saved preference, using dark in a fresh browser. */
function getTheme(): Theme {
  try {
    return window.localStorage.getItem(THEME_KEY) === "light" ? "light" : "dark";
  } catch {
    return "dark";
  }
}

/** Keeps theme selection available throughout sign-in and all workbench views. */
export function useTheme() {
  const [theme, setTheme] = useState<Theme>(getTheme);

  useLayoutEffect(() => {
    document.documentElement.dataset.theme = theme;
    try {
      window.localStorage.setItem(THEME_KEY, theme);
    } catch {
      // The theme still works if the browser has disabled storage.
    }
  }, [theme]);

  const toggleTheme = useCallback(() => setTheme((current) => current === "dark" ? "light" : "dark"), []);
  return { theme, toggleTheme };
}
