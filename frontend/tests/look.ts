// The app's look (app/globals.css): helpers for tests that check a view takes its colours from the shared design
// variables instead of Tailwind's own palettes.

// A class that paints with a raw Tailwind palette (zinc-500, blue-600, red-50...) or plain white / black, under any
// variant (dark:, hover:...). The app's colours come from the CSS variables and the brand / danger / ok / warn names.
const RAW_COLOUR = /^(?:[a-z-]+:)*(?:bg|text|border|ring|divide|placeholder|decoration|from|via|to|fill|stroke)-(?:(?:zinc|gray|slate|neutral|stone|blue|sky|red|rose|green|emerald)-\d+|white|black)(?:\/[\d.]+)?$/;

/** Every class under `root` (itself included) that paints with a raw Tailwind palette colour. */
export function rawColourClasses(root: Element): string[] {
  const elements = [root, ...Array.from(root.querySelectorAll('[class]'))];
  return elements
    .flatMap((element) => (element.getAttribute('class') ?? '').split(/\s+/))
    .filter((name) => RAW_COLOUR.test(name));
}
