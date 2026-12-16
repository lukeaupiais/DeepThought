// @ts-check
import { defineConfig } from 'astro/config';
import starlight from '@astrojs/starlight';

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
		}),
	],
});
