# Andaaz Se web

React 18 + TypeScript + Vite + Tailwind CSS. Mobile-first viewer for a `RecipeOutput`
(`andaaz/schemas.py`), plus landing and upload pages.

## Run

```bash
pnpm install
bash scripts/make-demo-media.sh   # local only: copies the sample video and frames into public/demo/ (git-ignored)
pnpm dev                          # static demo mode at http://localhost:5173
```

- **Static demo mode** (`VITE_API_BASE` unset): `/demo` loads `public/demo/recipe.json` with
  `public/demo/video.mp4` and `public/demo/frames/<frame_id>.jpg`. `/demo/halwa-01` loads
  `public/demo/halwa-01.recipe.json`, the offline pipeline's output for `tests/fixtures/halwa-01`,
  which has no video (the UI shows evidence times but no replay). Uploads are disabled.
- **With the API**: `VITE_API_BASE=https://api.example.com pnpm dev` (or `pnpm build`). Uses the
  routes in `docs/ARCHITECTURE.md` ("HTTP API").

Routes: `/`, `/demo`, `/demo/:name`, `/upload`, `/r/:recordingId/:runId`,
`/r/:recordingId/:runId/status`. The host must serve `index.html` for unknown paths (SPA fallback).

## Checks

```bash
pnpm lint && pnpm test && pnpm build
```

## Regenerating the pipeline demo

From the repository root, materialise the fixture responses the e2e test uses, then:

```bash
uv run andaaz run tests/fixtures/halwa-01/recording.json --fixtures <responses> \
  --associations tests/fixtures/halwa-01/model_outputs/associations.json --out <tmp>
cp <tmp>/halwa-01/runs/local/recipe.json web/public/demo/halwa-01.recipe.json
```

Demo media comes from a recording we don't own: never commit `public/demo/*.mp4`,
`public/demo/frames/` or `public/demo/poster.jpg`.
