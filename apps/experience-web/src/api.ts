export const apiBase = import.meta.env.VITE_CONTROL_API_BASE_URL ?? "";

export function csrfToken(): string {
  for (const item of document.cookie.split("; ")) {
    const [name, ...rest] = item.split("=");
    if (name.endsWith("orqestra_csrf")) {
      return decodeURIComponent(rest.join("="));
    }
  }
  return "";
}
