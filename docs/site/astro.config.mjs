// @ts-check
import { defineConfig } from 'astro/config';
import starlight from '@astrojs/starlight';
import starlightLinksValidator from 'starlight-links-validator';

export default defineConfig({
	integrations: [
		starlight({
			title: 'DeepThought',
			description:
				'Code intelligence engine that turns source repositories into a queryable graph of code and system links.',
			favicon: '/favicon.svg',
			social: [
				{ icon: 'github', label: 'GitHub', href: 'https://github.com/lukeaupiais/DeepThought' },
			],
			editLink: {
				baseUrl: 'https://github.com/lukeaupiais/DeepThought/edit/main/docs/site/',
			},
			lastUpdated: true,
			// Fail the build on a link to a page or heading that does not exist.
			plugins: [starlightLinksValidator()],
			// Pages are listed by directory and ordered by their `sidebar.order`.
			sidebar: [
				{ label: 'Vision', items: [{ autogenerate: { directory: 'vision' } }] },
				{ label: 'Getting started', items: [{ autogenerate: { directory: 'getting-started' } }] },
				{ label: 'Viewer', items: [{ autogenerate: { directory: 'viewer' } }] },
				{ label: 'Architecture', items: [{ autogenerate: { directory: 'architecture' } }] },
				{ label: 'Design', items: [{ autogenerate: { directory: 'design' } }] },
				{ label: 'Guides', items: [{ autogenerate: { directory: 'guides' } }] },
				{ label: 'Reference', items: [{ autogenerate: { directory: 'reference' } }] },
				{ label: 'Research', items: [{ autogenerate: { directory: 'research' } }] },
				{ label: 'Contributing', items: [{ autogenerate: { directory: 'contributing' } }] },
			],
		}),
	],
});
