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
			// Custom pages in src/pages cannot be checked, so links to them are
			// allowed by path.
			plugins: [starlightLinksValidator({ exclude: ['/design/**'] })],
			// Pages in src/content/docs are listed by directory and ordered by
			// their `sidebar.order`. Custom pages in src/pages need a `link`.
			sidebar: [
				{ label: 'Getting started', items: [{ autogenerate: { directory: 'getting-started' } }] },
				{ label: 'Architecture', items: [{ autogenerate: { directory: 'architecture' } }] },
				{
					label: 'Design',
					items: [
						{ label: 'Graph design', link: '/design/graph/' },
						{ label: 'Planning engine', link: '/design/planning/' },
					],
				},
				{ label: 'Guides', items: [{ autogenerate: { directory: 'guides' } }] },
				{ label: 'Reference', items: [{ autogenerate: { directory: 'reference' } }] },
				{ label: 'Research', items: [{ autogenerate: { directory: 'research' } }] },
				{ label: 'Contributing', items: [{ autogenerate: { directory: 'contributing' } }] },
			],
		}),
	],
});
