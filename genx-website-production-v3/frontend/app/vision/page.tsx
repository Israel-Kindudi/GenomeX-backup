import type { Metadata } from "next";
import VisionSection from "@/components/VisionSection";

const title = "The GenX Vision";
const description =
  "Learn how GenX by Vortech Markets models financial markets through eight statistical Market DNA chromosomes and evolves strategies to match each instrument.";

export const metadata: Metadata = {
  title,
  description,
  alternates: {
    canonical: "/vision",
  },
  openGraph: {
    type: "website",
    title,
    description,
    url: "/vision",
  },
  twitter: {
    card: "summary",
    title,
    description,
  },
};

export default function VisionPage() {
  return (
    <main className="min-h-screen">
      <VisionSection />
    </main>
  );
}