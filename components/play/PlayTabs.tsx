import Link from "next/link";

/** New hand | Hand history: the two ways into /play, always side by side. */
export function PlayTabs({ active }: { active: "new" | "history" }) {
  const tab = (href: string, label: string, isActive: boolean) => (
    <Link
      href={href}
      className={`pt-choice${isActive ? " selected" : ""}`}
      aria-current={isActive ? "page" : undefined}
    >
      {label}
    </Link>
  );
  return (
    <nav className="pt-tabs" aria-label="Play">
      {tab("/play", "New hand", active === "new")}
      {tab("/play/history", "Hand history", active === "history")}
    </nav>
  );
}
