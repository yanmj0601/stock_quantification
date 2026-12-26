export type Page = 'research' | 'timing' | 'portfolio' | 'system';

type Route = {
  page: Page;
  section?: 'stocks' | 'users';
  study?: string;
  version?: string;
};

function decode(value?: string): string | undefined {
  if (!value) return;
  try { return decodeURIComponent(value); }
  catch { return value; }
}

export function readPage(hash: string): Route {
  const [route, id, detail] = hash.replace(/^#\/?/, '').split('/');
  switch (route) {
    case 'robot-signals':
    case 'stockPool':
      return { page: 'timing', section: 'stocks' };
    case 'research':
    case 'timing':
    case 'portfolio':
      return { page: route, study: decode(id), version: decode(detail) };
    case 'data':
      return { page: 'system' };
    case 'system':
      return id === 'users' ? { page: 'system', section: 'users' } : { page: 'system' };
    case 'users':
      return { page: 'system', section: 'users' };
    default:
      return { page: 'research' };
  }
}

export function visibleRoute(route: Route, admin: boolean): Route {
  return route.section === 'users' && !admin ? { page: 'system' } : route;
}
