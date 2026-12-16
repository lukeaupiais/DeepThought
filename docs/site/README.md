# DeepThought documentation site

The documentation site is built with [Astro Starlight](https://starlight.astro.build).
Pages live in `src/content/docs/` as Markdown (`.md`) or MDX (`.mdx`); each file
becomes a page at the matching URL.

## Run it locally

Requires Node.js 22.23.4 or newer.

```sh
cd docs/site
npm ci
npm run dev       # http://localhost:4321, reloads on save
npm run check     # type-check components and page front matter
npm run build     # static site in dist/; fails on broken internal links
npm run preview   # serve the built site
```

Where pages go, which format to use and how to add a custom HTML page are
described in `src/content/docs/contributing/writing-docs.mdx` (the
"Writing documentation" page on the site).
