# Console stylesheet

The Console serves compiled Tailwind 3 CSS from `console/static/tailwind.css`.
Both Console Dockerfiles rebuild it automatically from templates, JavaScript,
and Python sources. Node is used only in the build stage.

For local development, from the repository root:

```shell
npm --prefix console ci
npm --prefix console run build:css
```

Use `npm --prefix console run watch:css` while changing utility classes.
Commit the generated stylesheet alongside template changes so direct Python
runs also have current styles. Keep complete class names in templates, including
conditional expressions, so Tailwind can discover them.
