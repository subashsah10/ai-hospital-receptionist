import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = { title: "Hospital Receptionist", description: "Browser voice demo with synthetic data" };

export default function Layout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
