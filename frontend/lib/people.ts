// Initials and a steady colour for each person, so the same name looks the same everywhere.
const TINTS = ["#24508f", "#1f6f54", "#8a3b55", "#7a5a12", "#2f5d6b"];   // all readable with white letters

export const initials = (name: string) => name.split(" ").map((w) => w[0]).join("").slice(0, 2).toUpperCase();
export const tint = (name: string) => TINTS[Array.from(name).reduce((n, ch) => n + ch.charCodeAt(0), 0) % TINTS.length];
