import "@fontsource/instrument-sans/400.css";
import "@fontsource/instrument-sans/500.css";
import "@fontsource/instrument-sans/600.css";
import "@fontsource/instrument-sans/700.css";
import "@fontsource/jetbrains-mono/400.css";
import "./globals.css";

import type { Metadata } from "next";
import type { ReactNode } from "react";
import { Header } from "@/components/ui";
import { Providers } from "./providers";

export const metadata: Metadata = {
  title: "CodeVerify Agent: AI code reviewer with test-verified fixes",
  description: "An AI agent that finds bugs in open-source Python code and proves every fix with a test.",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body className="flex min-h-dvh flex-col">
        <Providers>
          <Header />
          <main className="mx-auto w-full max-w-[1600px] flex-1 px-5 sm:px-6 md:px-10 lg:px-16 xl:px-24">{children}</main>
          <footer className="mx-auto flex h-12 w-full max-w-[1600px] items-center justify-between gap-4 px-5 text-xs text-ink-faint sm:px-6 md:px-10 lg:px-16 xl:px-24">
            <span>Built by Pranav Nuthi</span>
            <a href="https://github.com/Pranav5543" className="nav-link hover:text-ink">github.com/Pranav5543</a>
          </footer>
        </Providers>
      </body>
    </html>
  );
}
