import type { Metadata } from "next";
import PricingSection from "@/components/PricingSection";
import FrameworkPillars from "@/components/FrameworkPillars";
import FrameworkStats from "@/components/FrameworkStats";
import GenXDNACanvas from "@/components/GenXDNACanvas";
import MasterEquityCard from "@/components/MasterEquityCard";
import { MasterReadout, VtgxReadout } from "@/components/HeroReadouts";
import { MasterEquityProvider } from "@/lib/MasterEquityContext";
import VisionSection from "@/components/VisionSection";
import SectionLink from "@/components/SectionLink";

const title = "GenX | Quantitative Trading Research by Vortech Markets";
const description =
  "GenX combines Market DNA, statistical analysis, backtesting, and genetic algorithms to research and evaluate quantitative trading strategies.";

export const metadata: Metadata = {
  title,
  description,
  alternates: {
    canonical: "/",
  },
  openGraph: {
    type: "website",
    title,
    description,
    url: "/",
  },
  twitter: {
    card: "summary",
    title,
    description,
  },
};

const softwareApplicationStructuredData = {
  "@context": "https://schema.org",
  "@type": "SoftwareApplication",
  "@id": "https://genx.vortech.markets/#software",
  name: "GenX",
  url: "https://genx.vortech.markets/",
  description,
  applicationCategory: "BusinessApplication",
  operatingSystem: "Web",
  publisher: { "@id": "https://vortech.markets/#organization" },
  featureList: [
    "Market DNA statistical analysis",
    "Quantitative trading strategy research",
    "Backtesting and genetic optimisation",
  ],
};

export default function Home() {
  return (
    <main className="min-h-screen">
      <script
        type="application/ld+json"
        dangerouslySetInnerHTML={{
          __html: JSON.stringify(softwareApplicationStructuredData).replace(
            /</g,
            "\\u003c"
          ),
        }}
      />
      <MasterEquityProvider>
      <section className="genx-hero">
        <div className="genx-hero-shell">
          <header className="genx-hero-copy">
            <span className="genx-hero-eyebrow site-eyebrow">
              <span className="genx-hero-indicator" aria-hidden="true" />
              Quantitative Trading Platform
            </span>
            <h2 className="section-title">
              Where Markets
              <br />
              Meet <span className="gradient-text">Genetics</span>
            </h2>
            <p className="genx-hero-lede">
              GenX models each market as a chromosome-like data structure, the
              Market DNA, and evolves strategy parameters with a genetic
              algorithm guided by statistical fitness.
            </p>
            <div className="genx-hero-actions">
              <SectionLink href="/#vision" className="btn-primary">
                Explore Our Vision
              </SectionLink>
              <SectionLink href="/#master-equity-curve" className="btn-ghost">
                See Live Performance <span className="ml-2">↓</span>
              </SectionLink>
            </div>
            <ul className="genx-hero-stats" aria-label="GenX highlights">
              <li className="genx-hero-stat">
                <strong className="genx-hero-stat-value">8</strong>
                <span className="genx-hero-stat-label">DNA chromosomes</span>
              </li>
              <li className="genx-hero-stat">
                <strong className="genx-hero-stat-value">25+</strong>
                <span className="genx-hero-stat-label">Strategies</span>
              </li>
              <li className="genx-hero-stat">
                <strong className="genx-hero-stat-value">GA</strong>
                <span className="genx-hero-stat-label">Optimisation</span>
              </li>
            </ul>
          </header>

          <div className="genx-hero-visual">
            <div className="genx-hero-visual-index" aria-hidden="true">
              <span>GX / 01</span>
              <span>GENETIC SYSTEMS</span>
            </div>
            <MasterReadout />
            <GenXDNACanvas />
            <VtgxReadout />
          </div>
        </div>
      </section>

      <VisionSection />
      <FrameworkStats />
      <MasterEquityCard />
      </MasterEquityProvider>

      <FrameworkPillars />

      <PricingSection />
    </main>
  );
}