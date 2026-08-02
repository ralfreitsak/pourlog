import type { MetadataRoute } from "next";

export default function manifest(): MetadataRoute.Manifest {
  return {
    name: "Sipster",
    short_name: "Sipster",
    description: "Logi, hinda ja avasta jooke koos oma sõpradega.",
    start_url: "/",
    display: "standalone",
    background_color: "#f3f0e8",
    theme_color: "#191a17",
    orientation: "portrait-primary",
    icons: [
      { src: "/icon-192.png", sizes: "192x192", type: "image/png" },
      { src: "/icon-512.png", sizes: "512x512", type: "image/png" },
    ],
  };
}
