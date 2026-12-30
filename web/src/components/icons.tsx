import type { ReactNode } from "react";

const paths: Record<string, ReactNode> = {
  compass: (
    <>
      <circle cx="12" cy="12" r="10" />
      <path d="m16.8 7.2-3.1 6.5-6.5 3.1 3.1-6.5z" />
    </>
  ),
  chat: (
    <>
      <path d="M21 11.5a9 9 0 0 1-12.6 8.3L3 21l1.1-5A9 9 0 1 1 21 11.5Z" />
      <path d="M8.5 11h.1m3.4 0h.1m3.4 0h.1" strokeWidth="2.8" />
    </>
  ),
  trophy: <path d="M7 3h10v6a5 5 0 0 1-10 0zM7 5H3v2a5 5 0 0 0 5 5m9-7h4v2a5 5 0 0 1-5 5M12 14v4m-4 3 1-3h6l1 3z" />,
  book: <path d="M3 4q4-2 9 1v16q-5-3-9-1zm18 0q-4-2-9 1v16q5-3 9-1z" />,
  archive: <path d="M4 7v13h16V7M3 3h18v4H3zm6 8h6" />,
  right: <path d="m9 5 7 7-7 7" />,
  left: <path d="m15 5-7 7 7 7" />,
  open: <path d="M8 3H3v5m13-5h5v5M3 16v5h5m8 0h5v-5" />,
  close: <path d="M6 6l12 12M6 18 18 6" />,
  check: <path d="m4 12 5 5L20 6" />,
  plane: <path d="M3 11 21 3l-7 18-3-7zM11 14 21 3" />,
  star: <path d="M10 3q0 9-8 9 8 0 8 9 0-9 8-9-8 0-8-9Z M19 2v6m-3-3h6" />,
  route: (
    <>
      <circle cx="5" cy="6" r="3" />
      <circle cx="19" cy="18" r="3" />
      <path d="M8 6h8a3 3 0 0 1 0 6H8a3 3 0 0 0 0 6h8" />
    </>
  ),
  lock: (
    <>
      <rect x="5" y="10" width="14" height="11" rx="2" />
      <path d="M8 10V7a4 4 0 0 1 8 0v3m-4 5v2" />
    </>
  ),
  leaf: <path d="M5 19Q-1 6 21 3c0 14-7 20-16 16ZM3 22l12-12m-6 6h5M12 13V9" />,
  arrow: <path d="M4 12h16m-6-6 6 6-6 6" />,
  time: (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="M12 6v6l4 2" />
    </>
  ),
  menu: <path d="M4 6h16M4 12h16M4 18h16" />,
  settings: (
    <>
      <circle cx="12" cy="12" r="3" />
      <path d="M12 2v3m0 14v3M4.9 4.9l2.1 2.1m10 10 2.1 2.1M2 12h3m14 0h3M4.9 19.1 7 17m10-10 2.1-2.1" />
    </>
  ),
};

export function Icon({ name }: { name: keyof typeof paths | string }) {
  return (
    <svg className="icon" viewBox="0 0 24 24" aria-hidden="true">
      {paths[name] || paths.star}
    </svg>
  );
}
