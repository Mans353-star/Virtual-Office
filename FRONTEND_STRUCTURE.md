# Frontend structure

The web interface is deliberately split into three files while remaining one connected page:

- `index.html`: semantic HTML, page sections, forms, and element IDs.
- `static/css/mintora.css`: theme tokens, responsive layout, components, and visual states.
- `static/js/mintora.js`: API calls, UI state, rendering, event handling, and theme behavior.

Flask serves `index.html` at `/` and the two assets from its standard `/static/` route. Keep asset references same-origin so the existing Content Security Policy can use `'self'`.

## Change rules

1. Add or change page structure in HTML; do not put style or script blocks there.
2. Add visual rules and reusable classes in the CSS file; avoid style attributes in HTML or generated templates.
3. Put behavior and data binding in the JS file; dynamic values may be applied through DOM properties (for example, progress width) rather than embedding CSS declarations in markup.
4. Do not duplicate IDs or add inline event-handler attributes.
5. Validate HTML, JavaScript syntax, Python compilation, and the application integration tests after frontend changes.

## Backend boundary

`app.py` remains the Flask composition/route entry point for now. Domain modules such as tenant management, security, cloud access, media processing, approvals, and compliance stay separate. Extracting more route/business logic from `app.py` is a separate, test-led change: move one domain at a time behind stable interfaces, preserve routes and tenant scoping, and compare behavior before/after. Do not combine that larger backend refactor with a frontend asset move.
