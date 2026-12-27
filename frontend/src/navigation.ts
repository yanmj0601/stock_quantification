export type Page = 'research' | 'paper' | 'stockPool' | 'system';
type Route = { page: Page; section?: 'users'; topicId?: string };

export function readPage(hash: string): Route {
  const [page, id] = hash.replace(/^#\/?/, '').split('/');
  if (page === 'system') return id === 'users' ? { page, section: 'users' } : { page };
  if (page === 'stockPool' || page === 'paper') return { page };
  if (page === 'research' && id && /^topic_[0-9a-f]{12}$/.test(id)) return { page, topicId: id };
  return { page: 'research' };
}

export function visibleRoute(route: Route, admin: boolean): Route {
  return route.section === 'users' && !admin ? { page: 'system' } : route;
}
