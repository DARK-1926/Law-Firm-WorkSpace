import "@fontsource-variable/schibsted-grotesk";
import "./globals.css";

export const metadata = { title: "Legal workspace prototype", description: "Local prototype for the Exploration Lab assignment" };

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
