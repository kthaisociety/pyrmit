/** @type {import('tailwindcss').Config} */
module.exports = {
  content: [
    "./app/**/*.{js,ts,jsx,tsx,mdx}",
    "./pages/**/*.{js,ts,jsx,tsx,mdx}",
    "./components/**/*.{js,ts,jsx,tsx,mdx}",
  ],
  theme: {
    extend: {
      // The colours of app/globals.css by name. brand and brand-dark repeat --brand and --brand-dark as literals:
      // Tailwind needs them for opacity variants such as ring-brand/20. brand-ink is the brand as text, lighter
      // on the dark page
      colors: {
        brand: { DEFAULT: '#2c5aa0', dark: '#234a86', tint: 'var(--brand-tint)', ink: 'var(--brand-ink)' },
        danger: { DEFAULT: 'var(--danger)', tint: 'var(--danger-tint)' },
        ok: { DEFAULT: 'var(--ok)', tint: 'var(--ok-tint)' },
        warn: { DEFAULT: 'var(--warn)', tint: 'var(--warn-tint)' },
      },
      fontFamily: { display: ['var(--font-display)', 'Inter', 'system-ui', 'sans-serif'] },
    },
  },
  plugins: [require('@tailwindcss/typography')],
}
