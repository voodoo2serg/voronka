export function Icon({ name }: { name: string }) {
  const paths: Record<string, string> = {
    home: 'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
    overview: 'M4 4h16v4H4z M4 11h7v9H4z M13 11h7v9h-7z',
    contacts: 'M8 3h8 M5 7h14v14H5z M9 11h6 M9 15h6',
    activity: 'M3 4h5v16H3z M10 4h5v12h-5z M17 4h4v9h-4z',
    inbox: 'M4 4h16v12H4z M4 16l8-5 8 5',
    deals: 'M3 4h5v16H3z M10 4h5v10h-5z M17 4h4v13h-4z',
    products: 'M12 3l9 9-9 9-9-9z',
    tasks: 'M5 12l4 4L20 5',
    orders: 'M8 21V3h6a5 5 0 010 10H5 M5 17h11',
    payments: 'M4 6h16v12H4z M4 10h16 M8 14h4',
    connections: 'M12 3v3 M12 18v3 M3 12h3 M18 12h3 M6.5 6.5l2 2 M15.5 15.5l2 2 M6.5 17.5l2-2 M15.5 8.5l2-2',
    media: 'M4 5h16v14H4z M8 15l3-4 2 3 3-5 4 6',
    chains: 'M7 7h10v4H7z M7 13h10v4H7z M5 9h2 M17 15h2',
    campaigns: 'M5 19L19 5 M5 5h14v14',
    analytics: 'M4 19V5 M4 19h16 M8 15v-4 M12 15V9 M16 15v-7',
    imports: 'M7 3v17 M3 16l4 4 4-4 M17 21V4 M13 8l4-4 4 4',
    settings: 'M12 8a4 4 0 100 8 4 4 0 000-8 M12 2v3 M12 19v3 M2 12h3 M19 12h3 M5 5l2 2 M17 17l2 2 M5 19l2-2 M17 7l2-2',
  };
  return (
    <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={paths[name] || paths.overview} />
    </svg>
  );
}
