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
      <body>
        <Providers>
          <Header />
          <main className="mx-auto max-w-6xl px-5 pb-24">{children}</main>
        </Providers>
      </body>
    </html>
  );
}
