"use client";

import Link from "next/link";
import { Canvas, useFrame } from "@react-three/fiber";
import { Sparkles } from "@react-three/drei";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import * as THREE from "three";

const COUNT = 720;
const MORPH_SECONDS = 1.6;

type Pillar = {
  id: string;
  step: string;
  title: string;
  short: string;
  accent: string;
  text: string;
  points: string[];
  href: string;
  cta: string;
  icon: ReactNode;
};

const PILLARS: Pillar[] = [
  {
    id: "dna",
    step: "01",
    title: "Market DNA",
    short: "The market, encoded",
    accent: "#38bdf8",
    text: "Each market is modelled as a chromosome-like data structure. Eight statistical chromosomes capture volatility, momentum, structure and more, giving every other part of GenX a shared language.",
    points: ["8 statistical chromosomes per market", "Volatility, momentum, structure and more", "Guides the genetic search downstream"],
    href: "/#vision",
    cta: "Read the vision",
    icon: (
      <svg viewBox="0 0 32 32" fill="none" aria-hidden="true" className="h-5 w-5">
        <g transform="rotate(35 16 16)" strokeLinecap="round">
          <path d="M11 2.5H21M11 11.3H21M11 20.7H21M11 29.5H21" stroke="#7dd3fc" strokeWidth="1" />
          <path d="M21 2C21 6 11 7.5 11 11.3S21 16.5 21 20.7S11 26 11 30" stroke="#38bdf8" strokeWidth="1.3" />
          <path d="M11 2C11 6 21 7.5 21 11.3S11 16.5 11 20.7S21 26 21 30" stroke="#0ea5e9" strokeWidth="1.3" />
        </g>
      </svg>
    ),
  },
  {
    id: "backtester",
    step: "02",
    title: "Fast Backtester",
    short: "Thousands of ideas, in minutes",
    accent: "#10b981",
    text: "Vectorized backtests run on pre-computed indicators, so thousands of parameter combinations are scored in minutes instead of days, producing the fitness data the optimiser needs.",
    points: ["Vectorized engine", "Pre-computed indicators", "Thousands of combos in minutes"],
    href: "/strategies",
    cta: "Browse strategies",
    icon: <span aria-hidden="true">📊</span>,
  },
  {
    id: "genetic",
    step: "03",
    title: "Genetic Optimisation",
    short: "Strategies that evolve",
    accent: "#f97316",
    text: "DNA-guided genetic algorithms evolve strategy parameters generation after generation, selecting on Sharpe, PnL and win rate. ML surrogates trained on GA logs can cut optimisation time by up to 5×.",
    points: ["Selection on Sharpe, PnL and win rate", "DNA-guided crossover and mutation", "ML surrogates for faster search"],
    href: "/research",
    cta: "See the ML layer",
    icon: <span aria-hidden="true">🎯</span>,
  },
  {
    id: "live",
    step: "04",
    title: "Live Trading",
    short: "From research to the market",
    accent: "#8b5cf6",
    text: "Evolved strategies run live through MT5 with regime detection, breakeven logic and ML filtering. Results stream to the dashboard and the public Master Account, and trade logs feed back into research.",
    points: ["MT5 integration", "Regime detection and breakeven logic", "ML filtering before execution"],
    href: "/dashboard",
    cta: "Open the Dashboard",
    icon: <span aria-hidden="true">🚀</span>,
  },
];

/* ---------- particle shapes ---------- */

function rngFactory(seed: number) {
  let s = seed >>> 0;
  return () => {
    s = (s + 0x6d2b79f5) >>> 0;
    let t = s;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

type Shape = { pos: Float32Array; col: Float32Array };

function buildShapes(): Shape[] {
  const rand = rngFactory(7);
  const make = (): Shape => ({ pos: new Float32Array(COUNT * 3), col: new Float32Array(COUNT * 3) });
  const put = (s: Shape, i: number, x: number, y: number, z: number, c: THREE.Color) => {
    s.pos.set([x, y, z], i * 3);
    s.col.set([c.r, c.g, c.b], i * 3);
  };

  // 01 - elongated double-helix chromosome
  const dna = make();
  const cA = new THREE.Color("#10b981");
  const cB = new THREE.Color("#f43f5e");
  const cR = new THREE.Color("#38bdf8");
  const rows = COUNT / 6;
  const tilt = -0.34;
  for (let i = 0; i < COUNT; i++) {
    const row = Math.floor(i / 6);
    const point = i % 6;
    const t = row / (rows - 1);
    const y = (t - 0.5) * 5.2;
    const angle = t * Math.PI * 8;
    const radius = 0.98;
    const strandA = [Math.sin(angle) * radius, Math.cos(angle) * radius];
    const strandB = [Math.sin(angle + Math.PI) * radius, Math.cos(angle + Math.PI) * radius];
    let x: number;
    let z: number;
    let color: THREE.Color;
    if (point < 2) {
      const strand = point === 0 ? strandA : strandB;
      x = strand[0];
      z = strand[1];
      color = point === 0 ? cA : cB;
    } else if (row % 3 === 0) {
      const fraction = (point - 1) / 5;
      x = THREE.MathUtils.lerp(strandA[0], strandB[0], fraction);
      z = THREE.MathUtils.lerp(strandA[1], strandB[1], fraction);
      color = cR;
    } else {
      const strand = point % 2 === 0 ? strandA : strandB;
      const jitter = (rand() - 0.5) * 0.045;
      x = strand[0] + jitter;
      z = strand[1] + jitter;
      color = point % 2 === 0 ? cA : cB;
    }
    const tiltedX = x * Math.cos(tilt) - y * Math.sin(tilt);
    const tiltedY = x * Math.sin(tilt) + y * Math.cos(tilt);
    put(dna, i, tiltedX * 1.08, tiltedY * 1.08, z * 1.08, color);
  }

  // 02 - parameter lattice: every point is one backtested combination
  const grid = make();
  const gLow = new THREE.Color("#10b981");
  const gHigh = new THREE.Color("#34d399");
  const best = new THREE.Color("#d1fae5");
  const tmp = new THREE.Color();
  for (let i = 0; i < COUNT; i++) {
    const x = i % 9;
    const y = Math.floor(i / 9) % 8;
    const z = Math.floor(i / 72);
    tmp.copy(gLow).lerp(gHigh, y / 7);
    put(
      grid,
      i,
      (x - 4) * 0.42 + (rand() - 0.5) * 0.04,
      (y - 3.5) * 0.46,
      (z - 4.5) * 0.36 + (rand() - 0.5) * 0.04,
      i % 37 === 0 ? best : tmp
    );
  }

  // 03 - bilateral brain with a clear midline and visible cortical folds
  const brain = make();
  const brainViolet = new THREE.Color("#8b5cf6");
  const brainPink = new THREE.Color("#ec4899");
  const brainCoral = new THREE.Color("#fb7185");
  const brainPeach = new THREE.Color("#fdba74");
  const brainHighlight = new THREE.Color("#fbcfe8");
  const brainCoolAccent = new THREE.Color("#c4b5fd");
  const brainShadow = new THREE.Color("#4c1d95");
  for (let i = 0; i < COUNT; i++) {
    const hemisphere = i < COUNT / 2 ? -1 : 1;
    const localIndex = i % (COUNT / 2);
    const vertical = 1 - 2 * ((localIndex + 0.5) / (COUNT / 2));
    const around = localIndex * Math.PI * (3 - Math.sqrt(5));
    const verticalRoundness = Math.sqrt(Math.max(0, 1 - vertical * vertical));
    const lobeProfile = 0.94 + 0.06 * Math.cos((vertical + 0.12) * Math.PI);
    const crossSection = verticalRoundness * lobeProfile;
    const fold = Math.sin(around * 6 + Math.sin(vertical * 5) * 1.2)
      * Math.cos(vertical * 13 - around * 1.5);
    const folds = 0.07 * fold + 0.025 * Math.sin(around * 11 + vertical * 9);
    const x = hemisphere * (
      0.16 + Math.abs(Math.cos(around)) * 1.02 * crossSection + folds * 0.25
    );
    const y = vertical * 1.22 + 0.025 * Math.sin(around * 3 + vertical * 5);
    const depth = Math.sin(around);
    const z = depth * 1.12 * crossSection + folds * 0.5;
    const colorMix = 0.5 + 0.5 * Math.sin(around * 2 + vertical * 5 + hemisphere);
    tmp.copy(brainViolet).lerp(brainPink, colorMix);
    if (depth < -0.15) tmp.lerp(brainShadow, (-depth - 0.15) * 0.48);
    if (fold > 0.3) tmp.lerp(brainPeach, (fold - 0.3) * 0.32);
    if (fold < -0.45) tmp.lerp(brainCoral, (-fold - 0.45) * 0.48);
    if (localIndex % 23 === 0) tmp.lerp(brainCoolAccent, 0.42);
    if (fold > 0.72) tmp.lerp(brainHighlight, 0.24);
    put(
      brain,
      i,
      x + (rand() - 0.5) * 0.025,
      y + (rand() - 0.5) * 0.025,
      z + (rand() - 0.5) * 0.025,
      tmp
    );
  }

  // 04 - live price trace with distinct OHLC candle bodies and wicks
  const live = make();
  const trend = (x: number) => 0.3 * Math.sin(x * 1.45) + x * 0.22;
  const line = new THREE.Color("#cbd5e1");
  const up = new THREE.Color("#10b981");
  const down = new THREE.Color("#f43f5e");
  const LINE = 144;
  const CANDLES = (COUNT - LINE) / 24;
  const candleData: { open: number; close: number; high: number; low: number }[] = [];
  let previousClose = trend(-2.3);
  for (let k = 0; k < CANDLES; k++) {
    const x = -2.3 + (4.6 * k) / (CANDLES - 1);
    const open = previousClose;
    const movement = trend(x) - trend(k === 0 ? -2.3 : -2.3 + (4.6 * (k - 1)) / (CANDLES - 1)) +
      (rand() - 0.52) * 0.42;
    const close = open + movement;
    const wick = 0.07 + rand() * 0.2;
    candleData.push({
      open,
      close,
      high: Math.max(open, close) + wick,
      low: Math.min(open, close) - wick,
    });
    previousClose = close;
  }

  for (let i = 0; i < LINE; i++) {
    const x = -2.3 + (4.6 * i) / (LINE - 1);
    const candlePosition = (i / (LINE - 1)) * (CANDLES - 1);
    const leftIndex = Math.floor(candlePosition);
    const rightIndex = Math.min(CANDLES - 1, leftIndex + 1);
    const fraction = candlePosition - leftIndex;
    const y = THREE.MathUtils.lerp(
      candleData[leftIndex].close,
      candleData[rightIndex].close,
      fraction
    );
    put(live, i, x, y, (rand() - 0.5) * 0.08, line);
  }

  for (let i = LINE; i < COUNT; i++) {
    const k = Math.floor((i - LINE) / 24);
    const j = (i - LINE) % 24;
    const x = -2.3 + (4.6 * k) / (CANDLES - 1);
    const candle = candleData[k];
    const color = candle.close >= candle.open ? up : down;

    if (j < 8) {
      const y = THREE.MathUtils.lerp(candle.low, candle.high, j / 7);
      put(live, i, x + (rand() - 0.5) * 0.025, y, 0.035, color);
    } else {
      const bodyLow = Math.min(candle.open, candle.close);
      const bodyHigh = Math.max(candle.open, candle.close);
      const bodyCenter = (bodyLow + bodyHigh) / 2;
      const bodyHeight = Math.max(bodyHigh - bodyLow, 0.12);
      const row = Math.floor((j - 8) / 4);
      const column = (j - 8) % 4;
      const y = bodyHeight === 0.12 && bodyHigh - bodyLow < 0.12
        ? bodyCenter + ((row / 3) - 0.5) * bodyHeight
        : bodyLow + (bodyHeight * row) / 3;
      put(live, i, x + ((column / 3) - 0.5) * 0.11, y, 0.07, color);
    }
  }

  let minY = Infinity;
  let maxY = -Infinity;
  for (let i = 1; i < live.pos.length; i += 3) {
    minY = Math.min(minY, live.pos[i]);
    maxY = Math.max(maxY, live.pos[i]);
  }
  const verticalCenter = (minY + maxY) / 2;
  for (let i = 1; i < live.pos.length; i += 3) {
    live.pos[i] -= verticalCenter;
  }
  for (let i = 0; i < live.pos.length; i += 3) {
    live.pos[i] *= 1.1;
    live.pos[i + 1] *= 1.1;
  }

  return [dna, grid, brain, live];
}

const easeInOutCubic = (t: number) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);

function useSprite() {
  return useMemo(() => {
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 64;
    const ctx = canvas.getContext("2d")!;
    const g = ctx.createRadialGradient(32, 32, 0, 32, 32, 32);
    g.addColorStop(0, "rgba(255,255,255,1)");
    g.addColorStop(0.35, "rgba(255,255,255,0.55)");
    g.addColorStop(1, "rgba(255,255,255,0)");
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, 64, 64);
    return new THREE.CanvasTexture(canvas);
  }, []);
}

function Particles({ active, reduced }: { active: number; reduced: boolean }) {
  const group = useRef<THREE.Group>(null);
  const sprite = useSprite();
  const shapes = useMemo(buildShapes, []);

  const { geometry, delays, swirl } = useMemo(() => {
    const rand = rngFactory(99);
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.BufferAttribute(new Float32Array(shapes[0].pos), 3));
    g.setAttribute("color", new THREE.BufferAttribute(new Float32Array(shapes[0].col), 3));
    return {
      geometry: g,
      delays: Float32Array.from({ length: COUNT }, () => rand()),
      swirl: Float32Array.from({ length: COUNT * 3 }, () => rand() * 2 - 1),
    };
  }, [shapes]);

  const sim = useRef({
    from: new Float32Array(shapes[0].pos),
    fromCol: new Float32Array(shapes[0].col),
    cur: new Float32Array(shapes[0].pos),
    curCol: new Float32Array(shapes[0].col),
    target: 0,
    t: 1,
  });

  useEffect(() => {
    const s = sim.current;
    if (s.target === active) return;
    s.from.set(s.cur);
    s.fromCol.set(s.curCol);
    s.target = active;
    s.t = reduced ? 1 : 0;
  }, [active, reduced]);

  useFrame(({ clock, pointer }, delta) => {
    const s = sim.current;
    const time = clock.getElapsedTime();
    const target = shapes[s.target];
    const posAttr = geometry.getAttribute("position") as THREE.BufferAttribute;
    const colAttr = geometry.getAttribute("color") as THREE.BufferAttribute;

    if (s.t < 1) s.t = Math.min(1, s.t + delta / MORPH_SECONDS);
    const settled = s.t >= 1;

    for (let i = 0; i < COUNT; i++) {
      const o = i * 3;
      const local = settled ? 1 : Math.min(1, Math.max(0, (s.t - delays[i] * 0.35) / 0.65));
      const e = easeInOutCubic(local);
      const arc = settled ? 0 : Math.sin(Math.PI * local) * 0.9;
      for (let k = 0; k < 3; k++) {
        s.cur[o + k] = s.from[o + k] + (target.pos[o + k] - s.from[o + k]) * e + swirl[o + k] * arc;
        s.curCol[o + k] = s.fromCol[o + k] + (target.col[o + k] - s.fromCol[o + k]) * e;
      }
      // travelling pulse: data flowing through the structure
      const glow = reduced ? 1 : 0.92 + 0.08 * Math.sin(time * 0.55 - s.cur[o + 1] * 0.6 + delays[i]);
      for (let k = 0; k < 3; k++) colAttr.array[o + k] = s.curCol[o + k] * glow;
      posAttr.array[o] = s.cur[o];
      posAttr.array[o + 1] = s.cur[o + 1];
      posAttr.array[o + 2] = s.cur[o + 2];
    }
    posAttr.needsUpdate = true;
    colAttr.needsUpdate = true;

    if (group.current && !reduced) {
      const g = group.current;
      const pointerEase = 1 - Math.exp(-delta * 0.9);
      g.rotation.y += delta * 0.075;
      g.rotation.x += (pointer.y * -0.12 - g.rotation.x) * pointerEase;
      g.rotation.z += (pointer.x * 0.08 - g.rotation.z) * pointerEase;
    }
  });

  return (
    <group ref={group} scale={1.12}>
      <points geometry={geometry}>
        <pointsMaterial
          map={sprite}
          size={0.09}
          sizeAttenuation
          vertexColors
          transparent
          depthWrite={false}
          blending={THREE.AdditiveBlending}
        />
      </points>
    </group>
  );
}

const SATELLITES = [
  { radius: 2.15, rotation: [0.8, 0.1, -0.5] as [number, number, number], speed: 0.24, phase: 0.2 },
  { radius: 2.45, rotation: [-0.55, 0.9, 0.35] as [number, number, number], speed: -0.18, phase: 2.3 },
  { radius: 2.3, rotation: [0.35, -0.75, 0.15] as [number, number, number], speed: 0.16, phase: 1.15 },
  { radius: 2.6, rotation: [-0.7, -0.3, -0.25] as [number, number, number], speed: -0.13, phase: 3.35 },
  { radius: 2.8, rotation: [0.12, 0.65, 0.42] as [number, number, number], speed: 0.11, phase: 5.2 },
];

function OrbitingSatellite({
  active,
  radius,
  rotation,
  speed,
  phase,
  accent,
  reduced,
}: {
  active: number;
  radius: number;
  rotation: [number, number, number];
  speed: number;
  phase: number;
  accent: string;
  reduced: boolean;
}) {
  const orbit = useRef<THREE.Group>(null);
  const material = useRef<THREE.MeshBasicMaterial>(null);
  const transition = useRef({ active, progress: 1 });

  useEffect(() => {
    if (transition.current.active === active) return;
    transition.current.active = active;
    transition.current.progress = reduced ? 1 : 0;
  }, [active, reduced]);

  useFrame(({ clock }, delta) => {
    if (!reduced && orbit.current) orbit.current.rotation.z = clock.getElapsedTime() * speed + phase;
    const state = transition.current;
    if (state.progress < 1) state.progress = Math.min(1, state.progress + delta / MORPH_SECONDS);
    if (material.current) {
      const fadeOut = 1 - state.progress / 0.18;
      const fadeIn = (state.progress - 0.82) / 0.18;
      const visibility = state.progress < 0.18 ? fadeOut : state.progress > 0.82 ? fadeIn : 0;
      material.current.opacity = 0.92 * THREE.MathUtils.clamp(visibility, 0, 1);
    }
  });

  return (
    <group ref={orbit} rotation={rotation}>
      <mesh position={[radius, 0, 0]}>
        <sphereGeometry args={[0.065, 16, 16]} />
        <meshBasicMaterial ref={material} color={accent} transparent opacity={0.92} />
      </mesh>
    </group>
  );
}

function FrameworkScene({ active, reduced, running }: { active: number; reduced: boolean; running: boolean }) {
  const accent = PILLARS[active].accent;
  return (
    <Canvas
      camera={{ position: [0, 0, 9.5], fov: 42 }}
      dpr={[1, 1.5]}
      frameloop={running ? "always" : "never"}
      gl={{ alpha: true, antialias: true, powerPreference: "low-power" }}
    >
      <group scale={0.78}>
        <Particles active={active} reduced={reduced} />
        {SATELLITES.map((satellite) => (
          <OrbitingSatellite
            key={satellite.phase}
            {...satellite}
            active={active}
            accent={accent}
            reduced={reduced}
          />
        ))}
      </group>
      <Sparkles count={88} scale={[7, 7, 4]} size={1.5} speed={reduced ? 0 : 0.3} color={accent} opacity={0.45} />
      <Sparkles count={22} scale={[6, 6, 3]} size={3.2} speed={reduced ? 0 : 0.15} color="#fda4af" opacity={0.42} />
    </Canvas>
  );
}

function PillarProgress({
  accent,
  paused,
  onComplete,
}: {
  accent: string;
  paused: boolean;
  onComplete: () => void;
}) {
  const barRef = useRef<HTMLDivElement>(null);
  const pausedRef = useRef(paused);
  pausedRef.current = paused;

  useEffect(() => {
    let progress = 0;
    let velocity = pausedRef.current ? 0 : 1 / 8000;
    let previousTime = performance.now();
    let frame = 0;

    const tick = (time: number) => {
      const delta = Math.min(time - previousTime, 64);
      previousTime = time;

      const targetVelocity = pausedRef.current ? 0 : 1 / 8000;
      const response = 1 - Math.exp(-delta / 220);
      velocity += (targetVelocity - velocity) * response;
      progress = Math.min(1, progress + velocity * delta);

      if (barRef.current) {
        barRef.current.style.transform = `scaleX(${progress})`;
        barRef.current.style.opacity = `${Math.min(1, progress / 0.04, (1 - progress) / 0.04)}`;
      }

      if (progress >= 1) {
        onComplete();
        return;
      }

      frame = requestAnimationFrame(tick);
    };

    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [onComplete]);

  return <div ref={barRef} className="pillar-progress h-full" style={{ background: accent }} />;
}

/* ---------- section ---------- */

export default function FrameworkPillars() {
  const [active, setActive] = useState(0);
  const [paused, setPaused] = useState(false);
  const [inView, setInView] = useState(false);
  const [reduced, setReduced] = useState(false);
  const sectionRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const pref = window.matchMedia("(prefers-reduced-motion: reduce)");
    const update = () => setReduced(pref.matches);
    update();
    pref.addEventListener("change", update);
    return () => pref.removeEventListener("change", update);
  }, []);

  useEffect(() => {
    const el = sectionRef.current;
    if (!el) return;
    const observer = new IntersectionObserver(([entry]) => setInView(entry.isIntersecting), {
      threshold: 0.15,
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  const next = useCallback(() => setActive((i) => (i + 1) % PILLARS.length), []);
  const pillar = PILLARS[active];
  const autoplay = inView && !reduced;

  return (
    <section className="px-6 py-20 md:py-24" aria-labelledby="framework-title">
      <div className="mx-auto max-w-6xl">
        <div className="mb-16 mt-12 text-center md:mb-20 md:mt-20">
          <span className="section-eyebrow site-eyebrow font-semibold uppercase tracking-widest text-[#10B981]">Our Framework</span>
          <h2 id="framework-title" className="section-title mb-4 mt-3 font-bold">
            The Four pillars of GenX
          </h2>
          <p className="section-description mx-auto max-w-2xl text-slate-400">
            One continuous loop: the market is encoded, tested at scale, evolved, and traded live. Every decision in
            GenX sits at the intersection of market structure, statistical rigor, evolutionary search, and live
            execution.
          </p>
        </div>

        <div
          ref={sectionRef}
          className="grid items-stretch gap-8 lg:grid-cols-[1.05fr_1fr]"
          onMouseEnter={() => setPaused(true)}
          onMouseLeave={() => setPaused(false)}
          onFocus={() => setPaused(true)}
          onBlur={() => setPaused(false)}
        >
          <div
            className="relative min-h-[26rem] overflow-hidden rounded-[28px] border border-white/10 bg-gradient-to-br from-[#161f2e]/60 to-[#0b0f17]/60 md:min-h-[32rem]"
            style={{ boxShadow: `0 0 80px -30px ${pillar.accent}66, 0 1px 0 0 rgb(255 255 255 / 12%) inset` }}
          >
            <div
              aria-hidden="true"
              className="pointer-events-none absolute inset-0 transition-opacity duration-700"
              style={{ background: `radial-gradient(60% 50% at 50% 50%, ${pillar.accent}22, transparent 70%)` }}
            />
            <div className="absolute inset-0" role="img" aria-label={`3D animation illustrating ${pillar.title}`}>
              <FrameworkScene active={active} reduced={reduced} running={inView} />
            </div>

            <div className="pointer-events-none absolute left-6 top-5 flex items-center gap-3">
              <span className="site-eyebrow text-[11px] font-semibold tabular-nums tracking-widest" style={{ color: pillar.accent }}>
                {pillar.step} / 04
              </span>
              <span key={pillar.id} className="site-eyebrow pillar-fade text-[11px] font-semibold uppercase tracking-widest text-slate-300">
                {pillar.title}
              </span>
            </div>

            <div className="absolute inset-x-6 bottom-5 flex items-center gap-2" role="group" aria-label="Select pillar">
              {PILLARS.map((p, i) => (
                <button
                  key={p.id}
                  type="button"
                  onClick={() => setActive(i)}
                  aria-label={p.title}
                  aria-current={i === active}
                  className="framework-pillar-indicator h-5 flex-1"
                >
                  <span
                    className="block h-1 rounded-full transition-all duration-500"
                    style={{
                      background: i === active ? p.accent : "rgb(51 65 85 / 0.7)",
                      opacity: i === active ? 1 : 0.7,
                    }}
                  />
                </button>
              ))}
            </div>
          </div>

          <ol className="flex flex-col gap-3">
            {PILLARS.map((p, i) => {
              const open = i === active;
              return (
                <li
                  key={p.id}
                  className="overflow-hidden rounded-2xl border bg-[#0b0f17]/60 transition-colors duration-500"
                  style={{ borderColor: open ? `${p.accent}66` : "rgb(30 41 59 / 0.8)" }}
                >
                  <button
                    type="button"
                    onClick={() => setActive(i)}
                    aria-expanded={open}
                    aria-controls={`pillar-panel-${p.id}`}
                    className="framework-pillar-toggle flex w-full items-center gap-4 px-5 py-4 text-left"
                  >
                    <span
                      className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl text-lg transition-colors duration-500"
                      style={{
                        background: open ? `${p.accent}22` : "rgb(30 41 59 / 0.6)",
                        color: p.accent,
                      }}
                    >
                      {p.icon}
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="block text-[10px] font-semibold tabular-nums tracking-widest text-slate-500">
                        PILLAR {p.step}
                      </span>
                      <span className="block text-base font-semibold text-slate-100">{p.title}</span>
                      <span className="block truncate text-xs text-slate-500">{p.short}</span>
                    </span>
                    <span
                      aria-hidden="true"
                      className="text-slate-500 transition-transform duration-500"
                      style={{ transform: open ? "rotate(90deg)" : "none" }}
                    >
                      ›
                    </span>
                  </button>

                  <div
                    id={`pillar-panel-${p.id}`}
                    className="grid transition-[grid-template-rows] duration-500 ease-out"
                    style={{ gridTemplateRows: open ? "1fr" : "0fr" }}
                  >
                    <div className="overflow-hidden">
                      <div className={`px-5 pb-5 ${open ? "pillar-fade" : ""}`} key={open ? "open" : "closed"}>
                        <p className="text-sm leading-relaxed text-slate-400">{p.text}</p>
                        <ul className="mt-3 space-y-1.5">
                          {p.points.map((pt) => (
                            <li key={pt} className="flex items-start gap-2 text-xs text-slate-300">
                              <span
                                aria-hidden="true"
                                className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full"
                                style={{ background: p.accent }}
                              />
                              {pt}
                            </li>
                          ))}
                        </ul>
                        <div className="mt-4">
                          <Link
                            href={p.href}
                            className="rounded-full border px-3 py-1 text-[11px] font-semibold tracking-wide transition-colors hover:bg-white/5"
                            style={{ borderColor: `${p.accent}55`, color: p.accent }}
                            tabIndex={open ? 0 : -1}
                          >
                            {p.cta} →
                          </Link>
                        </div>
                      </div>
                      {open && autoplay && (
                        <div className="h-0.5 w-full bg-slate-800/80">
                          <PillarProgress key={active} accent={p.accent} paused={paused} onComplete={next} />
                        </div>
                      )}
                    </div>
                  </div>
                </li>
              );
            })}
          </ol>
        </div>

        <p className="section-description mx-auto mt-10 max-w-3xl text-center text-slate-500">
          Market DNA → Backtester → Optimiser → Live Trading, then back into research. Live results flow to the{" "}
          <Link href="/dashboard" className="text-slate-300 underline-offset-4 hover:underline">
            dashboard
          </Link>
          , the public Master Account, and the{" "}
          <Link href="/research" className="text-slate-300 underline-offset-4 hover:underline">
            ML research layer
          </Link>
          .
        </p>
      </div>
    </section>
  );
}
