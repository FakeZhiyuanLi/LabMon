// @ts-check
import { defineConfig } from 'astro/config';
import starlight from '@astrojs/starlight';

// The LabMon user guide, published at https://docs.labmon.betanine.dev/.
// Pages are in src/content/docs. Some are copied from ../docs by
// scripts/sync-docs.mjs before every build; edit those in ../docs, not here.
export default defineConfig({
	site: 'https://docs.labmon.betanine.dev',
	trailingSlash: 'always',
	integrations: [
		starlight({
			title: 'LabMon Guide',
			description:
				'How to install, use and run LabMon, a small self-hosted dashboard and alerts for your Tailscale homelab.',
			logo: { src: './src/assets/logo.svg', replacesTitle: false },
			favicon: '/favicon.svg',
			customCss: ['./src/styles/labmon.css'],
			// Wrap long lines in JSON and text, so pages fit a phone; shell lines
			// stay unwrapped so they can be copied exactly.
			expressiveCode: {
				defaultProps: { wrap: true, preserveIndent: true, overridesByLang: { 'sh,bash,shell': { wrap: false } } },
			},
			social: [{ icon: 'github', label: 'GitHub', href: 'https://github.com/FakeZhiyuanLi/LabMon' }],
			editLink: { baseUrl: 'https://github.com/FakeZhiyuanLi/LabMon/edit/main/guide/' },
			lastUpdated: false,
			credits: false,
			sidebar: [
				{
					label: 'Start here',
					items: [
						{ label: 'What LabMon is', slug: 'start/introduction' },
						{ label: 'Try the demo', slug: 'start/demo' },
						{ label: 'Set it up with your agent', slug: 'start/with-an-agent' },
						{ label: 'Install the hub', slug: 'start/install' },
						{ label: 'Add nodes', slug: 'start/add-nodes' },
						{ label: 'NAS appliances', slug: 'start/appliances' },
						{ label: 'Choose services', slug: 'start/services' },
						{ label: 'Questions and answers', slug: 'start/faq' },
					],
				},
				{
					label: 'Use the dashboard',
					items: [
						{ label: 'Find your way around', slug: 'dashboard/tour' },
						{ label: 'Edit the layout', slug: 'dashboard/layout' },
						{ label: 'Track projects and tasks', slug: 'dashboard/projects' },
						{ label: 'Watch your coding agents', slug: 'dashboard/agents' },
					],
				},
				{
					label: 'Work with agents',
					items: [
						{ label: 'Connect your agent', slug: 'agents/providers' },
						{ label: 'Work with your agent', slug: 'agents/agent-guide' },
						{ label: 'Install the agent hooks', slug: 'agents/hooks' },
					],
				},
				{
					label: 'Run it',
					items: [
						{ label: 'Keep it running', slug: 'operations/running' },
						{ label: 'Notification targets', slug: 'operations/notifications' },
					],
				},
				{
					label: 'Reference',
					items: [
						{ label: 'Hub configuration', slug: 'reference/configuration' },
						{ label: 'Widgets and pages', slug: 'reference/widgets' },
						{ label: 'Commands', slug: 'reference/commands' },
						{ label: 'Security model', slug: 'reference/security' },
						{ label: 'Architecture', slug: 'reference/architecture' },
					],
				},
			],
		}),
	],
});
