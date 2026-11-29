import { useEffect, useId, useRef } from 'react';

const LIGHT_BLOBS = [
  {
    color: [16, 185, 129], // #10B981 Emerald
    alpha: 0.18,
    bx: 0.22,
    by: 0.28,
    radiusFactor: 0.36,
    ampX: 0.09,
    ampY: 0.07,
    fx: 0.21,
    fy: 0.17,
    phaseX: 0.4,
    phaseY: 1.1,
  },
  {
    color: [110, 231, 183], // #6EE7B7 Soft Sage
    alpha: 0.22,
    bx: 0.74,
    by: 0.24,
    radiusFactor: 0.4,
    ampX: 0.08,
    ampY: 0.09,
    fx: 0.16,
    fy: 0.23,
    phaseX: 2.1,
    phaseY: 0.3,
  },
  {
    color: [214, 211, 209], // #D6D3D1 Warm Sand
    alpha: 0.22,
    bx: 0.5,
    by: 0.55,
    radiusFactor: 0.44,
    ampX: 0.07,
    ampY: 0.08,
    fx: 0.14,
    fy: 0.19,
    phaseX: 3.7,
    phaseY: 2.4,
  },
  {
    color: [13, 148, 136], // #0D9488 Muted Teal
    alpha: 0.15,
    bx: 0.82,
    by: 0.72,
    radiusFactor: 0.34,
    ampX: 0.08,
    ampY: 0.06,
    fx: 0.24,
    fy: 0.15,
    phaseX: 1.5,
    phaseY: 4.2,
  },
  {
    color: [16, 185, 129], // #10B981 Emerald
    alpha: 0.14,
    bx: 0.18,
    by: 0.78,
    radiusFactor: 0.32,
    ampX: 0.06,
    ampY: 0.08,
    fx: 0.19,
    fy: 0.22,
    phaseX: 5.0,
    phaseY: 1.9,
  },
  {
    color: [110, 231, 183], // #6EE7B7 Soft Sage
    alpha: 0.17,
    bx: 0.46,
    by: 0.16,
    radiusFactor: 0.3,
    ampX: 0.09,
    ampY: 0.05,
    fx: 0.18,
    fy: 0.14,
    phaseX: 2.9,
    phaseY: 3.6,
  },
];

const DARK_BLOBS = [
  {
    color: [5, 150, 105], // #059669 Emerald
    alpha: 0.16,
    bx: 0.22,
    by: 0.28,
    radiusFactor: 0.36,
    ampX: 0.09,
    ampY: 0.07,
    fx: 0.21,
    fy: 0.17,
    phaseX: 0.4,
    phaseY: 1.1,
  },
  {
    color: [15, 118, 110], // #0F766E Deep Teal
    alpha: 0.18,
    bx: 0.74,
    by: 0.24,
    radiusFactor: 0.4,
    ampX: 0.08,
    ampY: 0.09,
    fx: 0.16,
    fy: 0.23,
    phaseX: 2.1,
    phaseY: 0.3,
  },
  {
    color: [51, 65, 85], // #334155 Slate Violet
    alpha: 0.18,
    bx: 0.5,
    by: 0.55,
    radiusFactor: 0.44,
    ampX: 0.07,
    ampY: 0.08,
    fx: 0.14,
    fy: 0.19,
    phaseX: 3.7,
    phaseY: 2.4,
  },
  {
    color: [15, 118, 110], // #0F766E Deep Teal
    alpha: 0.14,
    bx: 0.82,
    by: 0.72,
    radiusFactor: 0.34,
    ampX: 0.08,
    ampY: 0.06,
    fx: 0.24,
    fy: 0.15,
    phaseX: 1.5,
    phaseY: 4.2,
  },
  {
    color: [5, 150, 105], // #059669 Emerald
    alpha: 0.12,
    bx: 0.18,
    by: 0.78,
    radiusFactor: 0.32,
    ampX: 0.06,
    ampY: 0.08,
    fx: 0.19,
    fy: 0.22,
    phaseX: 5.0,
    phaseY: 1.9,
  },
  {
    color: [51, 65, 85], // #334155 Slate Violet
    alpha: 0.15,
    bx: 0.46,
    by: 0.16,
    radiusFactor: 0.3,
    ampX: 0.09,
    ampY: 0.05,
    fx: 0.18,
    fy: 0.14,
    phaseX: 2.9,
    phaseY: 3.6,
  },
];

function isDarkThemeActive() {
  if (typeof document === 'undefined') return false;
  const root = document.documentElement;
  return (
    root.getAttribute('data-theme') === 'dark' ||
    root.classList.contains('dark')
  );
}

function lerp(start, end, factor) {
  return start + (end - start) * factor;
}

/**
 * Subtle zero-dependency "Ink-on-Paper" fluid watercolor canvas background.
 * Uses radial gradients + CSS blur + faint SVG paper grain and reacts to theme
 * changes and pointer movement with pointer-events disabled.
 */
export default function FluidBackground({ className = '', style }) {
  const wrapperRef = useRef(null);
  const canvasRef = useRef(null);
  const noiseFilterId = useId().replace(/:/g, '');

  useEffect(() => {
    const wrapper = wrapperRef.current;
    const canvas = canvasRef.current;
    if (!wrapper || !canvas) return undefined;

    const ctx = canvas.getContext('2d');
    if (!ctx) return undefined;

    let isDark = isDarkThemeActive();
    let width = 0;
    let height = 0;
    let rafId = null;
    let startTime = performance.now();

    const motionQuery = window.matchMedia('(prefers-reduced-motion: reduce)');
    let reducedMotion = motionQuery.matches;

    // Smoothly interpolated pointer state in canvas pixel space
    const pointer = {
      targetX: 0.5,
      targetY: 0.5,
      x: 0.5,
      y: 0.5,
      targetStrength: 0,
      strength: 0,
    };

    // Per-blob liquid wake displacement so nearby blobs drift aside smoothly
    const blobOffsets = LIGHT_BLOBS.map(() => ({ dx: 0, dy: 0 }));

    const resizeCanvas = () => {
      const rect = canvas.getBoundingClientRect();
      const nextWidth = Math.max(Math.round(rect.width), 1);
      const nextHeight = Math.max(Math.round(rect.height), 1);
      const dpr = Math.min(window.devicePixelRatio || 1, 1.5);

      width = nextWidth;
      height = nextHeight;
      canvas.width = Math.round(nextWidth * dpr);
      canvas.height = Math.round(nextHeight * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    };

    const drawFrame = (now) => {
      if (width <= 0 || height <= 0) return;

      const t = reducedMotion ? 0 : (now - startTime) * 0.001;
      const minDim = Math.min(width, height);
      const blobs = isDark ? DARK_BLOBS : LIGHT_BLOBS;

      ctx.clearRect(0, 0, width, height);

      if (!reducedMotion) {
        pointer.x = lerp(pointer.x, pointer.targetX, 0.05);
        pointer.y = lerp(pointer.y, pointer.targetY, 0.05);
        pointer.strength = lerp(pointer.strength, pointer.targetStrength, 0.045);
      } else {
        pointer.strength = 0;
      }

      const cursorPxX = pointer.x * width;
      const cursorPxY = pointer.y * height;
      const wakeRadius = minDim * 0.42;

      for (let i = 0; i < blobs.length; i += 1) {
        const blob = blobs[i];
        const offset = blobOffsets[i];

        const baseX =
          (blob.bx + Math.sin(t * blob.fx + blob.phaseX) * blob.ampX) * width;
        const baseY =
          (blob.by + Math.cos(t * blob.fy + blob.phaseY) * blob.ampY) * height;

        // Gently push nearby blobs away from the cursor like liquid ink
        let desiredDx = 0;
        let desiredDy = 0;
        if (!reducedMotion && pointer.strength > 0.01) {
          const diffX = baseX - cursorPxX;
          const diffY = baseY - cursorPxY;
          const dist = Math.hypot(diffX, diffY);
          if (dist > 1 && dist < wakeRadius) {
            const push =
              Math.pow(1 - dist / wakeRadius, 1.6) *
              (minDim * 0.09) *
              pointer.strength;
            desiredDx = (diffX / dist) * push;
            desiredDy = (diffY / dist) * push;
          }
        }

        offset.dx = lerp(offset.dx, desiredDx, 0.05);
        offset.dy = lerp(offset.dy, desiredDy, 0.05);

        const cx = baseX + offset.dx;
        const cy = baseY + offset.dy;
        const breathe = 1 + Math.sin(t * 0.28 + blob.phaseX) * 0.06;
        const radius = minDim * blob.radiusFactor * breathe;

        const [r, g, b] = blob.color;
        const gradient = ctx.createRadialGradient(cx, cy, 0, cx, cy, radius);
        gradient.addColorStop(0, `rgba(${r}, ${g}, ${b}, ${blob.alpha})`);
        gradient.addColorStop(
          0.55,
          `rgba(${r}, ${g}, ${b}, ${(blob.alpha * 0.45).toFixed(3)})`
        );
        gradient.addColorStop(1, `rgba(${r}, ${g}, ${b}, 0)`);

        ctx.fillStyle = gradient;
        ctx.beginPath();
        ctx.arc(cx, cy, radius, 0, Math.PI * 2);
        ctx.fill();
      }

      // Subtle cursor ink bloom following pointer lazily
      if (!reducedMotion && pointer.strength > 0.01) {
        const bloomRadius = minDim * 0.26;
        const bloomRgb = isDark ? '5, 150, 105' : '16, 185, 129';
        const bloomAlpha = (isDark ? 0.14 : 0.13) * pointer.strength;
        const bloomGrad = ctx.createRadialGradient(
          cursorPxX,
          cursorPxY,
          0,
          cursorPxX,
          cursorPxY,
          bloomRadius
        );
        bloomGrad.addColorStop(0, `rgba(${bloomRgb}, ${bloomAlpha.toFixed(3)})`);
        bloomGrad.addColorStop(
          0.5,
          `rgba(${bloomRgb}, ${(bloomAlpha * 0.4).toFixed(3)})`
        );
        bloomGrad.addColorStop(1, `rgba(${bloomRgb}, 0)`);

        ctx.fillStyle = bloomGrad;
        ctx.beginPath();
        ctx.arc(cursorPxX, cursorPxY, bloomRadius, 0, Math.PI * 2);
        ctx.fill();
      }
    };

    const tick = (now) => {
      drawFrame(now);
      if (!reducedMotion) {
        rafId = window.requestAnimationFrame(tick);
      } else {
        rafId = null;
      }
    };

    const startLoop = () => {
      if (rafId !== null) {
        window.cancelAnimationFrame(rafId);
        rafId = null;
      }
      if (reducedMotion) {
        drawFrame(performance.now());
      } else {
        startTime = performance.now();
        rafId = window.requestAnimationFrame(tick);
      }
    };

    const handleMouseMove = (event) => {
      if (reducedMotion) return;
      const rect = canvas.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) return;

      const normX = (event.clientX - rect.left) / rect.width;
      const normY = (event.clientY - rect.top) / rect.height;
      pointer.targetX = Math.max(-0.15, Math.min(1.15, normX));
      pointer.targetY = Math.max(-0.15, Math.min(1.15, normY));

      const insideWrapper = wrapper.getBoundingClientRect();
      const inHero =
        event.clientX >= insideWrapper.left &&
        event.clientX <= insideWrapper.right &&
        event.clientY >= insideWrapper.top &&
        event.clientY <= insideWrapper.bottom;
      pointer.targetStrength = inHero ? 1 : 0.35;
    };

    const handleMouseLeave = () => {
      pointer.targetStrength = 0;
    };

    const handleResize = () => {
      resizeCanvas();
      if (reducedMotion) {
        drawFrame(performance.now());
      }
    };

    const handleMotionChange = (event) => {
      reducedMotion = event.matches;
      startLoop();
    };

    const themeObserver = new MutationObserver(() => {
      const nextDark = isDarkThemeActive();
      if (nextDark !== isDark) {
        isDark = nextDark;
        if (reducedMotion) {
          drawFrame(performance.now());
        }
      }
    });

    themeObserver.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['data-theme', 'class'],
    });

    let resizeObserver = null;
    if (typeof ResizeObserver !== 'undefined') {
      resizeObserver = new ResizeObserver(handleResize);
      resizeObserver.observe(wrapper);
    }

    resizeCanvas();
    startLoop();

    window.addEventListener('resize', handleResize);
    window.addEventListener('mousemove', handleMouseMove, { passive: true });
    document.addEventListener('mouseleave', handleMouseLeave);
    motionQuery.addEventListener('change', handleMotionChange);

    return () => {
      if (rafId !== null) {
        window.cancelAnimationFrame(rafId);
      }
      window.removeEventListener('resize', handleResize);
      window.removeEventListener('mousemove', handleMouseMove);
      document.removeEventListener('mouseleave', handleMouseLeave);
      motionQuery.removeEventListener('change', handleMotionChange);
      themeObserver.disconnect();
      if (resizeObserver) {
        resizeObserver.disconnect();
      }
    };
  }, []);

  return (
    <div
      ref={wrapperRef}
      aria-hidden="true"
      className={`pointer-events-none ${className}`.trim()}
      style={{
        position: 'absolute',
        inset: 0,
        overflow: 'hidden',
        pointerEvents: 'none',
        zIndex: 0,
        ...style,
      }}
    >
      <canvas
        ref={canvasRef}
        style={{
          position: 'absolute',
          inset: '-10%',
          width: '120%',
          height: '120%',
          display: 'block',
          filter: 'blur(84px)',
          transform: 'translateZ(0)',
          pointerEvents: 'none',
        }}
      />
      <svg
        width="100%"
        height="100%"
        xmlns="http://www.w3.org/2000/svg"
        style={{
          position: 'absolute',
          inset: 0,
          width: '100%',
          height: '100%',
          opacity: 0.03,
          pointerEvents: 'none',
        }}
      >
        <filter id={noiseFilterId}>
          <feTurbulence
            type="fractalNoise"
            baseFrequency="0.82"
            numOctaves="3"
            stitchTiles="stitch"
          />
        </filter>
        <rect width="100%" height="100%" filter={`url(#${noiseFilterId})`} />
      </svg>
    </div>
  );
}
