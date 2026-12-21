import { useEffect } from 'react';

export default function ParticleBackground() {
  useEffect(() => {
    const canvas = document.getElementById("global-particles");
    if (!canvas) return;

    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    // Set canvas size
    const setCanvasSize = () => {
      canvas.width = window.innerWidth;
      canvas.height = window.innerHeight;
    };

    setCanvasSize();

    // Phones and anyone who asked for less motion get the dots drawn once and left still: a
    // full-screen canvas redrawn 60 times a second costs battery on every page.
    const still =
      window.matchMedia?.("(prefers-reduced-motion: reduce)").matches || window.matchMedia?.("(max-width: 767px)").matches;

    // Particle class
    class Particle {
      constructor() {
        this.x = Math.random() * canvas.width;
        this.y = Math.random() * canvas.height;
        this.size = Math.random() * 3 + 1;
        this.speedX = (Math.random() - 0.5) * 0.5;
        this.speedY = (Math.random() - 0.5) * 0.5;
        this.color = `rgba(16, 185, 129, ${Math.random() * 0.25 + 0.1})`; // Lighter emerald color, softer opacity
      }

      update() {
        this.x += this.speedX;
        this.y += this.speedY;

        if (this.x > canvas.width) this.x = 0;
        if (this.x < 0) this.x = canvas.width;
        if (this.y > canvas.height) this.y = 0;
        if (this.y < 0) this.y = canvas.height;
      }

      draw() {
        if (!ctx) return;
        ctx.fillStyle = this.color;
        ctx.beginPath();
        ctx.arc(this.x, this.y, this.size, 0, Math.PI * 2);
        ctx.fill();
      }
    }

    const particles = [];
    const particleCount = Math.min(
      100000,
      Math.floor((canvas.width * canvas.height) / 8000)
    );

    for (let i = 0; i < particleCount; i++) {
      particles.push(new Particle());
    }

    let animationFrameId;
    let lastFrame = 0;

    const drawAll = (move) => {
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      for (const particle of particles) {
        if (move) particle.update();
        particle.draw();
      }
    };

    // The dots drift slowly, so 30 frames a second looks the same as 60 for half the work.
    const animate = (now) => {
      if (now - lastFrame >= 33) {
        lastFrame = now;
        drawAll(true);
      }
      animationFrameId = requestAnimationFrame(animate);
    };

    const onResize = () => {
      setCanvasSize();
      if (still) drawAll(false);
    };
    window.addEventListener("resize", onResize);

    if (still) drawAll(false);
    else animationFrameId = requestAnimationFrame(animate);

    return () => {
      window.removeEventListener("resize", onResize);
      cancelAnimationFrame(animationFrameId);
    };
  }, []);

  return (
    <canvas
      id="global-particles"
      className="pointer-events-none fixed inset-0 z-[0] h-full w-full opacity-75"
      style={{ zIndex: 0 }}
    />
  );
}
