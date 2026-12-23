"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { RippleMark } from "./icons";

const LINKS = [
  { href: "/", label: "My stop" },
  { href: "/commute/", label: "Commute" },
  { href: "/network/", label: "Network" },
  { href: "/simulate/", label: "Simulate" },
  { href: "/map/", label: "Speeds" },
  { href: "/scoreboard/", label: "Scoreboard" },
  { href: "/about/", label: "About" },
];

export function SiteHeader() {
  const path = usePathname();
  const norm = (p: string) => (p.endsWith("/") ? p : `${p}/`);
  return (
    <header className="site-header">
      <div className="inner">
        <Link href="/" className="wordmark" aria-label="Ripple home">
          <RippleMark size={24} />
          <span className="word">Ripple</span>
        </Link>
        <nav className="nav" aria-label="Main">
          {LINKS.map((l) => (
            <Link key={l.href} href={l.href} aria-current={norm(path) === l.href ? "page" : undefined}>
              {l.label}
            </Link>
          ))}
        </nav>
      </div>
    </header>
  );
}
