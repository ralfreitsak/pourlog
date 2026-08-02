import type { Metadata, Viewport } from "next";
import { headers } from "next/headers";
import "./globals.css";

export async function generateMetadata(): Promise<Metadata> {
  const requestHeaders = await headers();
  const host = requestHeaders.get("x-forwarded-host") || requestHeaders.get("host") || "localhost:3000";
  const protocol = requestHeaders.get("x-forwarded-proto") || (host.startsWith("localhost") ? "http" : "https");
  const origin = `${protocol}://${host}`;
  return {
    title: "Sipster — jäta iga hea lonks meelde",
    description: "Logi, hinda ja avasta jooke koos oma sõpradega.",
    applicationName: "Sipster",
    manifest: "/manifest.webmanifest",
    appleWebApp: {
      capable: true,
      statusBarStyle: "black-translucent",
      title: "Sipster",
    },
    formatDetection: { telephone: false },
    openGraph: {
      title: "Sipster",
      description: "Jäta iga hea lonks meelde.",
      images: [{ url: `${origin}/og.png`, width: 1536, height: 904, alt: "Sipster" }],
    },
    twitter: {
      card: "summary_large_image",
      title: "Sipster",
      description: "Jäta iga hea lonks meelde.",
      images: [`${origin}/og.png`],
    },
  };
}

export const viewport: Viewport = {
  themeColor: "#191a17",
  colorScheme: "light",
  width: "device-width",
  initialScale: 1,
  viewportFit: "cover",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="et">
      <body>{children}</body>
    </html>
  );
}
