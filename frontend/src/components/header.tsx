"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Logo } from "./motion";

const LINKS = [
  { href: "/", label: "Scans" },
  { href: "/eval", label: "Accuracy" },
];

export function Header() {
  const path = usePathname();
  const [scrolled, setScrolled] = useState(false);
  const bar = useRef<HTMLDivElement>(null);
  const nav = useRef<HTMLElement>(null);
  const [line, setLine] = useState({ x: 0, w: 0, on: false });

  // shrink + progress line while scrolling
  useEffect(() => {
    const on = () => {
      const y = window.scrollY;
      setScrolled(y > 12);
      const max = document.documentElement.scrollHeight - window.innerHeight;
      bar.current?.style.setProperty("--p", String(max > 0 ? Math.min(1, y / max) : 0));
    };
    on();
    window.addEventListener("scroll", on, { passive: true });
    window.addEventListener("resize", on);
    return () => (window.removeEventListener("scroll", on), window.removeEventListener("resize", on));
  }, []);

  // one green underline: rests under the current page, glides to whatever the pointer is on
  const moveTo = (el: Element | null) => {
    const n = nav.current;
    if (!n || !el) return setLine((l) => ({ ...l, on: false }));
    const a = el.getBoundingClientRect(), b = n.getBoundingClientRect();
    setLine({ x: a.left - b.left, w: a.width, on: true });
  };
  const rest = () => moveTo(nav.current?.querySelector("[data-active='true']") ?? null);
  useLayoutEffect(() => {
    rest();
    const t = window.setTimeout(rest, 300); // after fonts settle
    window.addEventListener("resize", rest);
    return () => (clearTimeout(t), window.removeEventListener("resize", rest));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path, scrolled]);

  return (
    <header className="sticky top-0 z-30 h-16">
      <div ref={bar}
           className={`relative border-b transition-[height,background-color,box-shadow,border-color] duration-300 ${scrolled
             ? "h-12 border-rule/70 bg-sheet/80 shadow-[0_8px_24px_-14px_rgb(27_36_48/0.3)] backdrop-blur-md"
             : "h-16 border-rule bg-sheet/85 backdrop-blur"}`}>
        <div className="mx-auto flex h-full w-full max-w-[1600px] items-center justify-between gap-4 px-5 sm:px-6 md:px-10 lg:px-16 xl:px-24">
          <Link href="/" aria-label="CodeVerify Agent, home"
                className={`flex shrink-0 items-center font-bold tracking-tight transition-[font-size] duration-300 ${scrolled ? "text-[15px] sm:text-[16px]" : "text-[15px] min-[380px]:text-[16px] sm:text-[18px]"}`}>
            <Logo />
          </Link>
          <nav ref={nav} onMouseLeave={rest} className="relative flex items-center gap-3 text-[13px] text-ink-soft min-[380px]:gap-4 sm:gap-7 sm:text-[15px]">
            {LINKS.map((l) => {
              const active = l.href === "/" ? path === "/" || path.startsWith("/scans") || path.startsWith("/findings") : path.startsWith(l.href);
              return (
                <Link key={l.href} href={l.href} data-active={active} onMouseEnter={(e) => moveTo(e.currentTarget)}
                      className={`py-1.5 transition-colors hover:text-ink ${active ? "text-ink" : ""}`}>{l.label}</Link>
              );
            })}
            <a href="https://github.com/Pranav5543/CodeVerify-Agent" target="_blank" rel="noreferrer" onMouseEnter={(e) => moveTo(e.currentTarget)}
               className="src-link inline-flex items-center gap-1.5 py-1.5 transition-colors hover:text-ink">
              <svg viewBox="0 0 16 16" width="15" height="15" style={{ width: "1em", height: "1em" }} aria-hidden><path fill="currentColor" d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg>
              <span className="hidden min-[420px]:inline">Source</span>
              <span className="src-arrow text-[0.85em]" aria-hidden>↗</span>
            </a>
            <span aria-hidden className="pointer-events-none absolute bottom-0 left-0 h-[2px] rounded-full bg-pass transition-[transform,width,opacity] duration-300 ease-[cubic-bezier(.2,.8,.2,1)]"
                  style={{ width: line.w, transform: `translateX(${line.x}px)`, opacity: line.on ? 1 : 0 }} />
          </nav>
        </div>
        <span aria-hidden className="scroll-progress" />
      </div>
    </header>
  );
}
