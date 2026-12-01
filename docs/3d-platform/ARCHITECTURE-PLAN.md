# Plan-to-3D Collaboration Platform — Architecture Plan (v0.1)

Status: proposal for review. No application code yet.
Working name in this document: **"Platform"** (rename freely).

---

## 0. Guiding decisions (the short version)

| # | Decision | Why |
|---|----------|-----|
| 1 | **The source of truth is a semantic building model ("BIM-lite IR"), not a mesh.** Walls, openings, rooms, slabs, stairs, levels — as parametric JSON. GLB is a *derived, cacheable build artifact*. | Lets us re-generate geometry on every edit, keep stable object IDs for annotations, export IFC later, and let users *fix* the parse instead of re-uploading. |
| 2 | **Parsing (Python) and geometry (TypeScript) are separate.** Python turns drawings into IR. A single TS `scene-builder` package turns IR into geometry — the *same code* runs in the browser (live edit preview) and in a Node worker (baking optimized GLB). | One geometry kernel, no drift between "what you see while editing" and "what gets published". Python keeps the best CAD/CV/OCR ecosystem. |
| 3 | **Human-in-the-loop is a product feature, not a fallback.** Every import ends in a "Review & Calibrate" step (2D overlay editor) with confidence scores. | Permit drawings ("גרמושקה") are too varied for 100% automation. Users trust a tool they can correct in 2 minutes; they abandon one that silently gets it wrong. |
| 4 | **Web-first XR (WebXR) with a thin native escape hatch for iOS AR only** (USDZ → AR Quick Look). | Quest + Android + Vision Pro (VR) work in-browser today. iPhone/iPad Safari still has no WebXR AR, so we export USDZ for Quick Look rather than ship a native app. |
| 5 | **Self-hostable CRDT realtime (Yjs + Hocuspocus)**, comments authoritative in Postgres. | Cost control at scale, data residency (Israeli clients/gov permits), and Yjs is the de-facto standard. Liveblocks is the "go faster" alternative (see §3). |
| 6 | **Durable workflow engine (Temporal) for the conversion pipeline.** | The pipeline is multi-step, long-running, cross-language (TS + Python SDKs), must retry partial steps, and must *pause for a human* (calibration review) — exactly Temporal's model. |

---

## 1. Technical architecture & stack

### 1.1 Frontend & 3D/XR engine

| Layer | Choice | Notes / alternatives considered |
|-------|--------|--------------------------------|
| Web framework | **Next.js 15 (App Router) + React 19 + TypeScript (strict)** | SSR for marketing/dashboard, client components for the viewer. |
| UI | **Tailwind CSS v4 + shadcn/ui (Radix)** | Radix primitives are RTL-aware; Tailwind logical utilities (`ms-*`, `pe-*`) make RTL nearly free. |
| i18n / RTL | **next-intl**, `<html dir>` per locale, Hebrew + English from day 1 | See §4.5. |
| 3D engine | **Three.js via React Three Fiber (R3F) + drei** | Largest ecosystem, composes naturally with React state, best glTF tooling, `three-mesh-bvh` for fast raycasting on big models. |
| XR | **@react-three/xr (v6+)** on top of WebXR | Hand tracking, controllers, AR hit-test, anchors, teleport. |
| Text in 3D | **troika-three-text** | SDF text with proper bidi/RTL for Hebrew room labels and pin titles. |
| Client state | **Zustand** (viewer/UI) + **Yjs** (shared doc) + **TanStack Query** (server data) | |
| 2D review editor | **Konva / react-konva** over the rendered sheet image | Drag wall endpoints, draw calibration line, fix door swing. |

**Why not Babylon.js?** Babylon has an excellent built-in XR layer and inspector, and would be a solid choice. We prefer R3F because (a) the rest of the app is React and R3F makes the 3D scene "just components" bound to the same state as the UI, (b) the Three ecosystem (drei, BVH, troika, gltf-transform, postprocessing) is larger, and (c) hiring is easier. The cost: we assemble XR features ourselves via `@react-three/xr` instead of getting them out of the box.

**XR device matrix (realistic, late 2026):**

| Device | Mode | Path |
|--------|------|------|
| Meta Quest 3 / 3S / Pro | Immersive VR + passthrough AR | WebXR in Quest Browser (full: hands, anchors, hit-test, planes) |
| Android phones/tablets (ARCore) | Immersive AR | WebXR in Chrome (`immersive-ar`, hit-test, anchors) |
| Apple Vision Pro | Immersive VR | WebXR in Safari (visionOS 2+; natural input / transient-pointer). No `immersive-ar` → use Quick Look USDZ for "place model in room". |
| iPhone / iPad | AR | **No WebXR AR in Safari.** Fallback: server-generated **USDZ** opened with **AR Quick Look** (`<a rel="ar">`). Read-only, no live pins in AR. |
| Desktop | 3D | Orbit + first-person walk (WASD / click-to-walk), pointer-lock. |

Hybrid native app is **not justified for MVP**. Revisit only if iOS live-AR collaboration becomes a must-have (then: a thin Swift/RealityKit or Unity app that loads the same GLB + realtime protocol).

### 1.2 2D → 3D conversion pipeline (the core engine)

#### Stage A — Ingest & normalize
- **PDF**: `PyMuPDF (fitz)` — extracts vector paths (lines, curves, fills, stroke widths, colors), text spans with positions/fonts, embedded images; renders pages to raster at 200–400 DPI for CV and for the review UI.
  - Detect per page whether it is **vector, raster (scanned), or mixed** (ratio of path ops vs. full-page images).
- **DXF**: `ezdxf` — layers, blocks (INSERTs of doors/windows are gold), LWPOLYLINE/LINE/ARC/HATCH, DIMENSION entities, `$INSUNITS`, `$DWGCODEPAGE`.
- **DWG**: convert DWG → DXF in an isolated container using **ODA File Converter** (free to use but check redistribution/commercial terms; requires ODA membership for commercial SaaS) — alternative: **Autodesk Platform Services (APS) Model Derivative** as a paid fallback. Avoid LibreDWG in the product due to GPL + incomplete coverage.
- **Images (JPG/PNG/TIFF, phone photos of plans)**: treated as raster path with perspective correction.

#### Stage B — Sheet & region segmentation ("Garmoshka splitting")
A גרמושקה is typically one very long folded sheet (or several pages) holding: site plan, floor plans per level, roof plan, 2–4 sections, 4 elevations, area calculation tables, the title block / signatures, and the municipal stamp area.

1. **Region proposal**: cluster vector primitives (DBSCAN on bbox centers + whitespace gaps) — on raster, connected-component analysis on downsampled binarized image. Each cluster = candidate "drawing viewport".
2. **Region classification** into `FLOOR_PLAN | SECTION | ELEVATION | SITE_PLAN | ROOF_PLAN | TABLE | TITLE_BLOCK | DETAIL | OTHER` using signals:
   - Text cues near the region (Hebrew + English): "תכנית קומת קרקע", "קומה א'", "חתך א-א", "חזית צפונית", "תכנית גגות", "מפה מצבית", "טבלת שטחים", "1:100", "קנ\"מ".
   - Geometry cues: closed-room topology (plans), ground line + stacked floor lines (sections/elevations), dense grid of text (tables).
   - A **layout-detection model** (RT-DETR / YOLO fine-tuned on our labeled sheets) for raster.
   - A **vision-LLM pass** (structured JSON output) as a tie-breaker and to read the title block (project, address, gush/helka, architect, date, revision). Cheap because it runs once per region at low resolution.
3. **Level association**: map each floor plan to a level name + elevation, using labels in the plan ("+0.00", "+3.20") and cross-referencing section drawings' level markers.

#### Stage C — Element extraction (hybrid vector + CV)
Run the **vector path first** whenever vectors exist; use CV for raster or to fill gaps.

| Element | Vector heuristics (PDF/DXF) | Raster / ML |
|---------|-----------------------------|-------------|
| **Walls** | DXF layer names (A-WALL, קירות…); pairs of parallel segments 10–60 cm apart (at scale); solid/hatched fills between them; thick stroke widths in PDF. Build centerline graph → snap/merge colinear → resolve T/L/X joins (Shapely). | Semantic segmentation model (wall / opening / room / background) trained on public floor-plan datasets (check licenses: CubiCasa5k is CC BY-NC → research only; we need our own labeled set for commercial use) + our labeled Israeli permit set. Vectorize mask → skeleton → line fitting. |
| **Doors** | Quarter-circle ARC + leaf LINE in a wall gap; DXF block names (DOOR, דלת). Gives width, hinge side, swing. | Object detector on raster. |
| **Windows** | 2–3 thin parallel lines inside a wall gap; block names; window schedule codes (ח1, ח2). Sill/head heights from elevations or defaults. | Object detector. |
| **Rooms** | `shapely.polygonize` on wall centerlines + door gaps closed → faces. Room name/area text inside polygon (e.g. "סלון 32.5 מ\"ר"). | Same, from vectorized mask. |
| **Stairs** | Repeated parallel short segments (treads) + arrow/"עלייה". | Detector. |
| **Columns** | Small filled rectangles/circles on structural grid. | Detector. |
| **Grid axes** | Bubble circles with letters/numbers at plan edges. Used to **align levels**. | OCR. |
| **Dimensions** | DXF DIMENSION entities; PDF: dimension text + tick marks + extension lines. Used for **scale calibration**. | OCR. |

**OCR**: Hebrew is the hard part. Use **Azure AI Document Intelligence (Read)** or **Google Document AI** (both handle Hebrew well); Tesseract `heb` as offline fallback. PaddleOCR's Hebrew support is weak.

#### Stage D — Scale calibration (robust consensus)
Collect independent scale hypotheses, each with a weight:
1. DXF `$INSUNITS` + drawing extents (strongest for CAD).
2. Explicit scale text near the region ("1:50", "קנ\"מ 1:100") × PDF page units (pt → mm).
3. Dimension strings matched to measured segment lengths (many samples).
4. Room-area labels vs. computed polygon area (√ ratio).
5. Graphic scale bar.
6. Plausibility priors (door widths 70–100 cm, wall thickness 10–40 cm, ceiling 2.5–3.2 m).

Solve with **RANSAC / weighted median** → `scale (m per unit)` + `confidence`. If confidence < threshold or hypotheses disagree > 2% → the review UI forces a **2-point calibration** ("click two ends of a known dimension, type 4.20 m").

#### Stage E — Intermediate Representation (IR) — "BIM-lite"
Versioned JSON (schema in `packages/schema`, shared TS ⇄ Python, see §2.3). Every element gets a **stable UUID** and a `source` back-reference (sheet, region, primitive IDs, confidence). Writing to IR — not to a mesh — is what makes review, editing, re-import diffing and annotations possible.

#### Stage F — Procedural 3D generation (`packages/scene-builder`, TypeScript)
- **Walls**: per wall, compute the footprint polygon with mitered joins from the wall graph; extrude to height. **Openings are cut in 2D**, in the wall's local (u = along wall, v = height) plane using **Clipper2** (polygon booleans) → triangulate faces with earcut. No 3D CSG for walls → fast, robust, deterministic. Wall faces are split per side (`left`, `right`, `top`, `ends`) and per room for per-side materials.
- **Doors / windows**: parametric GLB assets (frame, leaf, glass) placed with `EXT_mesh_gpu_instancing` → one draw call per type.
- **Floors / ceilings / slabs**: room polygons (with holes) triangulated; slab thickness per level.
- **Stairs**: parametric generator (straight, L, U) from run/rise.
- **Optional CSG** cases (sloped roofs, curved walls clipping) via **manifold-3d** (WASM).
- **Output**: glTF 2.0 / GLB via **gltf-transform** — meshopt compression, quantization, KTX2 (Basis) textures, material dedupe, `extras: { objectId, kind, levelId, face }` on every node so the viewer can map picks back to IR. Per-level chunked GLBs + a manifest (stream the current floor first). USDZ derived for iOS Quick Look (via `usd-core` Python or Three's USDZExporter in Node).

### 1.3 Real-time collaboration & spatial annotations

**Recommendation: Yjs + Hocuspocus (self-hosted, Node) with Redis pub/sub for horizontal scaling and Postgres persistence.**

| Option | Verdict |
|--------|---------|
| **Yjs + Hocuspocus** | ✅ Chosen. CRDT, offline-tolerant, open source, auth hooks, Postgres/S3 persistence, scales via Redis extension. |
| Liveblocks | Strong alternative: managed, includes comments/notifications primitives, fastest to MVP. Costs grow per MAU; vendor lock-in; data residency limits. Good choice if speed > control. |
| Supabase Realtime | Good for broadcast/presence and DB change feeds; no CRDT for concurrent edits of the model. |
| Raw WebSockets | We'd re-implement CRDT/conflict resolution. No. |

**What lives where:**

| Data | Store | Sync channel |
|------|-------|--------------|
| Presence (who's here, camera pose, laser pointer, selected object, XR avatar head/hands) | Yjs **awareness** (ephemeral) | Hocuspocus, throttled 10–20 Hz |
| Draft model edits (move wall, change material, add door) | **Yjs doc** per `ModelDraft` mirroring IR | Hocuspocus; snapshots to Postgres/S3 |
| Comments / pins / threads / statuses | **Postgres (authoritative)** | Write via API → broadcast `RealtimeEvent` on the project room; clients optimistic-update |
| Published versions | Immutable `ModelVersion` row + IR JSON + GLB in R2 | — |

Editing flow: users edit a **draft** collaboratively (CRDT). "Publish" freezes the IR → Temporal workflow bakes optimized GLB → new `ModelVersion`. Viewers on the published version get a "new version available" event. While editing, clients rebuild geometry locally with `scene-builder` (incremental, per element), so edits appear instantly without waiting for a bake.

**Spatial anchoring (persist accurately across geometry updates):** an annotation stores *several* layers of anchoring, resolved best-first:

1. **Semantic anchor** — `objectId` + `face` (e.g. wall `right` side) + **parametric coordinates** in that object's local frame (wall: `u` = distance from start along centerline normalized 0–1 plus absolute meters, `v` = height in meters; floor: room-local XY; door: relative to frame). If the wall is moved or lengthened, the pin moves with it.
2. **World anchor** — world-space `position` + `normal` at creation time (fallback and for sanity checks).
3. **Viewpoint** — camera position/target/FOV (and XR pose) so "go to comment" reproduces what the author saw.
4. **Sheet anchor** — the source 2D sheet + coordinate, so the same pin shows on the 2D plan view.

On a new version: resolve via semantic anchor → if the object was deleted, try **ID carry-over mapping** (new import matched to old IR by geometric overlap — Hungarian matching on IoU of footprints) → else mark the pin **"orphaned"**, show it at its world position with a warning and let the user re-attach. Picking uses `three-mesh-bvh` raycasts; the hit's node `extras.objectId/face` + hit point transformed into the object's local frame gives the parametric coords.

### 1.4 Backend, storage & compute

| Concern | Choice |
|---------|--------|
| API | **Next.js route handlers + tRPC** (typed end-to-end) for app CRUD in MVP. Extract to a standalone **Fastify** service when needed. Zod validation everywhere. |
| Auth & orgs | **Clerk** (orgs, invites, roles out of the box) — or **Better Auth** if we want fully self-hosted. Enterprise SSO later via WorkOS/Clerk. |
| DB | **PostgreSQL 16 (Neon or RDS) + Drizzle ORM** + **PostGIS** (optional, for 2D footprint queries/matching). Drizzle over Prisma: SQL-transparent, lighter, good migrations, no engine binary in workers. |
| Workflows / queues | **Temporal** (Temporal Cloud, or self-hosted) with TS workers (orchestration, GLB bake, notifications) and Python workers (parsing, CV, OCR). Retries per activity, heartbeats for long jobs, *signals* for "user finished calibration". MVP-lite alternative: Redis Streams + a `jobs` table. |
| Python workers | **Python 3.12, uv**, PyMuPDF, ezdxf, Shapely 2, NumPy, OpenCV, scikit-learn, PyTorch (ONNX Runtime for inference), Pydantic v2 (generated from shared schema). Packaged as containers; GPU pool only for raster/ML jobs. |
| Object storage | **Cloudflare R2** (S3 API, **zero egress** — critical for serving large GLBs) behind Cloudflare CDN. Presigned multipart uploads direct from browser. |
| Realtime | Hocuspocus cluster (Fly.io / Kubernetes), Redis for pub/sub. |
| Hosting | Web on Vercel (or containers); workers on Kubernetes / Fly / Modal (Modal is attractive for bursty GPU CV jobs). |
| Observability | OpenTelemetry → Grafana/Honeycomb; Sentry (web + Python); per-stage pipeline metrics (time, confidence, user-correction count = our quality KPI). |
| Security | Tenant isolation by `orgId` on every query (+ Postgres RLS later), malware scan on upload (ClamAV), parsers run in sandboxed containers with no network, signed URLs with short TTL. |

---

## 2. Project structure & deliverables

### 2.1 System architecture diagram

```mermaid
flowchart LR
  subgraph Clients
    W[Web app<br/>Next.js + R3F]
    XR[WebXR<br/>Quest / Android / AVP]
    IOS[iOS AR Quick Look<br/>USDZ]
  end

  subgraph Edge
    CDN[Cloudflare CDN]
  end

  subgraph Core["Core services"]
    API[Next.js API<br/>tRPC + Zod]
    RT[Realtime<br/>Hocuspocus / Yjs]
    TMP[(Temporal)]
  end

  subgraph Workers
    TSW[TS workers<br/>scene-builder, GLB bake,<br/>USDZ, notifications]
    PYW[Python workers<br/>ingest, segment, extract,<br/>OCR, calibrate → IR]
  end

  subgraph Data
    PG[(PostgreSQL<br/>+ PostGIS)]
    R2[(Cloudflare R2<br/>raw plans, renders,<br/>IR JSON, GLB, USDZ)]
    RD[(Redis<br/>pub/sub, cache)]
  end

  EXT[OCR / Vision-LLM APIs]

  W -- HTTPS --> API
  XR -- HTTPS --> API
  W <-- WSS --> RT
  XR <-- WSS --> RT
  W -- presigned upload --> R2
  CDN --> R2
  W -- GLB/textures --> CDN
  IOS -- USDZ --> CDN

  API --> PG
  API -- start workflow / signal --> TMP
  RT --> PG
  RT <--> RD
  API -- broadcast events --> RD

  TMP --> PYW
  TMP --> TSW
  PYW <--> R2
  PYW --> EXT
  TSW <--> R2
  TSW -- status / results --> API
```

**Conversion workflow (Temporal):**

```mermaid
sequenceDiagram
  participant U as User
  participant API
  participant T as Temporal
  participant PY as Python worker
  participant TS as TS worker
  U->>API: upload complete (fileId)
  API->>T: start ImportWorkflow(fileId)
  T->>PY: ingest + normalize (PDF/DXF/DWG→DXF)
  T->>PY: segment sheets/regions + classify
  T->>PY: extract elements per floor-plan region
  T->>PY: calibrate scale + align levels → IR draft
  T->>TS: build preview GLB from IR
  T-->>API: status = NEEDS_REVIEW (+confidence report)
  U->>API: review/fix in 2D editor, confirm
  API->>T: signal reviewConfirmed(irPatch)
  T->>TS: bake optimized GLB (+ per-level chunks, USDZ)
  T-->>API: ModelVersion READY
  API-->>U: realtime event: version ready
```

### 2.2 Monorepo layout

Turborepo + pnpm workspaces for TS; `uv` workspace for Python, living in the same repo.

```
platform/
├─ apps/
│  ├─ web/                    # Next.js app: dashboard, upload, review editor, viewer page, API (tRPC)
│  │  ├─ app/[locale]/...     # he / en routes, RTL aware
│  │  ├─ server/              # tRPC routers, auth, R2 presign, Temporal client
│  │  └─ ...
│  ├─ realtime/               # Hocuspocus server: auth hook, Yjs persistence, Redis scaling
│  └─ workers-ts/             # Temporal TS worker: workflows + activities (bake GLB, USDZ, notify)
├─ services/
│  └─ converter/              # Python (uv): Temporal Python worker
│     ├─ converter/ingest/    # pdf.py (PyMuPDF), dxf.py (ezdxf), dwg.py (ODA wrapper), raster.py
│     ├─ converter/segment/   # region proposal, sheet classification, title block
│     ├─ converter/extract/   # walls, openings, rooms, stairs, grids, dimensions
│     ├─ converter/ocr/       # provider adapters, Hebrew bidi fixes
│     ├─ converter/calibrate/ # scale consensus, level alignment
│     ├─ converter/ir/        # pydantic models (GENERATED from packages/schema)
│     ├─ models/              # ONNX weights (git-lfs / R2), model cards
│     └─ tests/fixtures/      # golden drawings → expected IR
├─ packages/
│  ├─ schema/                 # Zod + JSON Schema for IR, annotations, events (single source of truth; codegen → pydantic)
│  ├─ scene-builder/          # IR → Three.js geometry / glTF (runs in browser AND Node)
│  ├─ viewer/                 # R3F components: <ModelViewer>, walk/orbit controls, picking, pins, XR session, LOD streaming
│  ├─ collab/                 # Yjs doc bindings for IR, awareness types, RealtimeEvent client
│  ├─ db/                     # Drizzle schema, migrations, typed queries
│  ├─ ui/                     # shadcn-based design system (RTL-safe)
│  ├─ i18n/                   # message catalogs he/en, formatters (units, numbers)
│  └─ config/                 # tsconfig, eslint, tailwind presets
├─ infra/                     # docker-compose (pg, redis, temporal, minio), Terraform/Pulumi, k8s manifests
├─ datasets/                  # labeling tool config + dataset manifests (data itself in R2)
├─ docs/                      # ADRs, this plan
├─ turbo.json  pnpm-workspace.yaml  pyproject.toml (uv workspace)
```

Local dev: `docker compose up` (Postgres, Redis, Temporal dev server, MinIO as R2 stand-in) + `pnpm dev` + `uv run converter-worker`.

### 2.3 Database schema & core TypeScript interfaces

#### SQL (Drizzle will generate this; shown as SQL for clarity)

```sql
-- Tenancy & access
CREATE TABLE organizations (id uuid PK, name text, plan text, created_at timestamptz);
CREATE TABLE users        (id uuid PK, external_auth_id text UNIQUE, email text, name text, locale text DEFAULT 'he');
CREATE TABLE memberships  (org_id uuid FK, user_id uuid FK, role text CHECK (role IN ('owner','admin','member')), PRIMARY KEY (org_id,user_id));

CREATE TABLE projects (
  id uuid PK, org_id uuid FK NOT NULL,
  name text NOT NULL, address text, gush text, helka text,   -- Israeli parcel ids (optional)
  units text DEFAULT 'metric', north_angle_deg real,
  created_by uuid FK, created_at timestamptz, archived_at timestamptz
);
CREATE TABLE project_members (project_id uuid FK, user_id uuid FK,
  role text CHECK (role IN ('owner','editor','commenter','viewer')), PRIMARY KEY (project_id,user_id));
CREATE TABLE share_links (id uuid PK, project_id uuid FK, role text, token_hash text, expires_at timestamptz);

-- Source documents
CREATE TABLE source_files (
  id uuid PK, project_id uuid FK, storage_key text, original_name text,
  mime text, kind text CHECK (kind IN ('pdf','dxf','dwg','image')), size_bytes bigint, sha256 text,
  uploaded_by uuid FK, created_at timestamptz
);
CREATE TABLE sheets (               -- a page of a PDF, a layout/paper space of a DXF
  id uuid PK, source_file_id uuid FK, page_index int, width real, height real, unit text,
  content_type text CHECK (content_type IN ('vector','raster','mixed')), render_key text
);
CREATE TABLE blueprint_layers (     -- a detected region/viewport on a sheet (a "drawing")
  id uuid PK, sheet_id uuid FK, bbox jsonb, rotation_deg real,
  classification text,              -- FLOOR_PLAN | SECTION | ELEVATION | SITE_PLAN | ROOF_PLAN | TABLE | TITLE_BLOCK | DETAIL | OTHER
  classification_confidence real, title text, level_id uuid NULL,
  scale_m_per_unit double precision, scale_confidence real, scale_method text,
  calibration jsonb,                -- user 2-point calibration if any
  transform_to_level jsonb          -- 2D affine: region coords → level coords (alignment)
);

-- Import pipeline
CREATE TABLE import_jobs (
  id uuid PK, project_id uuid FK, source_file_ids uuid[], workflow_id text,
  status text CHECK (status IN ('queued','processing','needs_review','building','ready','failed','canceled')),
  stage text, progress real, report jsonb, error jsonb, created_by uuid FK, created_at timestamptz, updated_at timestamptz
);

-- Models
CREATE TABLE model_versions (
  id uuid PK, project_id uuid FK, version_number int, parent_version_id uuid NULL,
  import_job_id uuid NULL, ir_key text,          -- IR JSON in R2 (immutable)
  ir_schema_version text,
  manifest_key text,                              -- GLB chunk manifest
  usdz_key text NULL, stats jsonb,               -- tris, draw calls, bytes per level
  status text CHECK (status IN ('building','ready','failed')),
  published_by uuid FK, published_at timestamptz, notes text,
  UNIQUE (project_id, version_number)
);
CREATE TABLE model_drafts (        -- the live collaborative draft (Yjs)
  id uuid PK, project_id uuid FK, base_version_id uuid FK, ydoc_state bytea, updated_at timestamptz
);
CREATE TABLE scene_objects (        -- denormalized index of IR elements per version (search, anchors, carry-over)
  version_id uuid FK, object_id uuid, kind text, level_id uuid, name text,
  footprint geometry(Polygon) NULL, props jsonb, PRIMARY KEY (version_id, object_id)
);
CREATE TABLE object_id_mappings (   -- carry-over when re-importing a revised plan
  from_version_id uuid, to_version_id uuid, from_object_id uuid, to_object_id uuid NULL, score real
);

-- Collaboration
CREATE TABLE annotations (
  id uuid PK, project_id uuid FK, created_in_version_id uuid FK,
  anchor jsonb NOT NULL,            -- SpatialAnchor (see TS)
  resolved_anchor_cache jsonb,      -- last resolved world pos per version
  status text CHECK (status IN ('open','in_progress','resolved','orphaned')),
  category text, priority text, assignee_id uuid NULL, due_date date NULL,
  title text, created_by uuid FK, created_at timestamptz, updated_at timestamptz, deleted_at timestamptz
);
CREATE TABLE comments (id uuid PK, annotation_id uuid FK, author_id uuid FK, body jsonb /* rich text, mentions */, created_at timestamptz, edited_at timestamptz);
CREATE TABLE attachments (id uuid PK, comment_id uuid FK, storage_key text, mime text);
CREATE TABLE viewpoints (id uuid PK, project_id uuid FK, name text, camera jsonb, version_id uuid, created_by uuid FK);
CREATE TABLE activity_log (id bigserial PK, project_id uuid, actor_id uuid, type text, payload jsonb, created_at timestamptz);
CREATE TABLE notifications (id uuid PK, user_id uuid, type text, payload jsonb, read_at timestamptz);
```

#### Core TypeScript interfaces (`packages/schema`, Zod-backed)

```ts
// ---------- primitives ----------
export type UUID = string;
export type Vec2 = [number, number];          // meters, level-local XY (X east, Y north)
export type Vec3 = [number, number, number];  // meters, world (Y up, glTF convention)
export type Quat = [number, number, number, number];

export interface Confidence { value: number; method: string } // 0..1

export interface SourceRef {
  sheetId: UUID;
  layerId: UUID;            // BlueprintLayer (region)
  primitiveIds?: string[];  // PDF path ids / DXF handles
  bbox?: [number, number, number, number];
  confidence: Confidence;
}

// ---------- Project ----------
export type ProjectRole = 'owner' | 'editor' | 'commenter' | 'viewer';

export interface Project {
  id: UUID;
  orgId: UUID;
  name: string;
  address?: string;
  parcel?: { gush?: string; helka?: string };
  units: 'metric' | 'imperial';
  northAngleDeg?: number;
  latestVersionId?: UUID;
  draftId?: UUID;
  createdBy: UUID;
  createdAt: string;
}

// ---------- BlueprintLayer (a drawing region on a sheet) ----------
export type DrawingKind =
  | 'FLOOR_PLAN' | 'SECTION' | 'ELEVATION' | 'SITE_PLAN' | 'ROOF_PLAN'
  | 'TABLE' | 'TITLE_BLOCK' | 'DETAIL' | 'OTHER';

export interface ScaleCalibration {
  metersPerUnit: number;
  confidence: Confidence;
  method: 'insunits' | 'scale_text' | 'dimensions' | 'room_areas' | 'scale_bar' | 'user_two_point';
  evidence?: Array<{ method: string; value: number; weight: number }>;
  userPoints?: { a: Vec2; b: Vec2; meters: number };
}

export interface BlueprintLayer {
  id: UUID;
  sheetId: UUID;
  bbox: [number, number, number, number]; // sheet units
  rotationDeg: number;
  kind: DrawingKind;
  kindConfidence: Confidence;
  title?: string;                          // e.g. "תכנית קומת קרקע"
  levelId?: UUID;
  scale?: ScaleCalibration;
  toLevelTransform?: [number, number, number, number, number, number]; // 2D affine
}

// ---------- IR (BIM-lite) ----------
export interface BuildingIR {
  schemaVersion: '1.0';
  projectId: UUID;
  levels: Level[];
  grids?: GridAxis[];
  materials: Record<string, MaterialDef>;
}

export interface Level {
  id: UUID; name: string;           // "קומת קרקע"
  elevation: number;                // m, top of slab
  height: number;                   // floor-to-floor
  slabThickness: number;
  elements: SceneObject[];
}

export type SceneObject = Wall | Opening | Room | Slab | Stair | Column | Furniture;

interface BaseObject {
  id: UUID;                 // STABLE across edits and (via mapping) re-imports
  kind: SceneObject['kind'];
  levelId: UUID;
  name?: string;
  source?: SourceRef;       // where it came from in the 2D plan
  locked?: boolean;
  props?: Record<string, unknown>;
}

export interface Wall extends BaseObject {
  kind: 'wall';
  start: Vec2; end: Vec2;           // centerline
  thickness: number; height: number; baseOffset: number;
  curve?: { bulge: number };        // arcs
  materialLeft?: string; materialRight?: string;
  structural?: boolean;
}

export interface Opening extends BaseObject {
  kind: 'opening';
  type: 'door' | 'window' | 'void';
  hostWallId: UUID;
  offset: number;                   // m from wall start to opening center
  width: number; height: number; sillHeight: number;
  swing?: { hinge: 'start' | 'end'; side: 'left' | 'right'; angleDeg: number };
  assetId?: string;                 // parametric asset family
  code?: string;                    // schedule code e.g. "ח1"
}

export interface Room extends BaseObject {
  kind: 'room';
  polygon: Vec2[]; holes?: Vec2[][];
  label?: string;                   // "סלון"
  declaredArea?: number;            // from plan text, m²
  computedArea: number;
  floorMaterial?: string; ceilingHeight?: number;
}

export interface Slab   extends BaseObject { kind: 'slab';   polygon: Vec2[]; holes?: Vec2[][]; thickness: number }
export interface Stair  extends BaseObject { kind: 'stair';  shape: 'straight' | 'L' | 'U' | 'spiral'; path: Vec2[]; width: number; risers: number; toLevelId: UUID }
export interface Column extends BaseObject { kind: 'column'; center: Vec2; profile: { type: 'rect'; w: number; d: number } | { type: 'circle'; r: number }; height: number }
export interface Furniture extends BaseObject { kind: 'furniture'; assetId: string; position: Vec2; rotationDeg: number; scale?: Vec3 }

export interface GridAxis { id: UUID; label: string; start: Vec2; end: Vec2 }
export interface MaterialDef { id: string; name: string; baseColor: string; roughness: number; metalness: number; textureKey?: string }

// ---------- Spatial annotations ----------
export type SurfaceFace = 'left' | 'right' | 'top' | 'bottom' | 'start' | 'end' | 'floor' | 'ceiling' | 'any';

export interface SpatialAnchor {
  /** 1. semantic — preferred, survives geometry edits */
  semantic?: {
    objectId: UUID;
    face: SurfaceFace;
    /** object-local parametric coords. Wall: u = meters along centerline from start, v = meters above base, w = offset from face */
    local: { u: number; v: number; w?: number };
    uNormalized?: number;           // 0..1 along wall, used if wall length changed
  };
  /** 2. world — fallback + sanity check */
  world: { position: Vec3; normal: Vec3 };
  /** 3. how the author was looking at it */
  viewpoint?: CameraPose;
  /** 4. 2D plan link */
  sheet?: { layerId: UUID; point: Vec2 };
  createdInVersionId: UUID;
}

export interface CameraPose {
  position: Vec3; target: Vec3; fov: number;
  mode: 'orbit' | 'walk' | 'xr';
  xrPose?: { position: Vec3; orientation: Quat };
  levelId?: UUID;
}

export type AnnotationStatus = 'open' | 'in_progress' | 'resolved' | 'orphaned';

export interface SpatialAnnotation {
  id: UUID;
  projectId: UUID;
  anchor: SpatialAnchor;
  title: string;
  status: AnnotationStatus;
  category?: 'issue' | 'question' | 'change_request' | 'note';
  priority?: 'low' | 'medium' | 'high';
  assigneeId?: UUID;
  dueDate?: string;
  comments: Comment[];
  createdBy: UUID;
  createdAt: string;
  updatedAt: string;
}

export interface Comment {
  id: UUID; annotationId: UUID; authorId: UUID;
  body: RichText;                   // ProseMirror JSON; mentions; dir auto
  attachments?: { id: UUID; url: string; mime: string }[];
  createdAt: string; editedAt?: string;
}
export type RichText = { type: 'doc'; content: unknown[] };

// ---------- Realtime ----------
/** Ephemeral presence carried in Yjs awareness */
export interface PresenceState {
  userId: UUID; name: string; color: string; avatarUrl?: string;
  camera?: CameraPose;
  pointer?: { position: Vec3; normal: Vec3 } | null;  // laser / hover
  selection?: UUID[];
  device: 'desktop' | 'mobile' | 'vr' | 'ar';
  xr?: { head: { p: Vec3; q: Quat }; left?: { p: Vec3; q: Quat }; right?: { p: Vec3; q: Quat } };
}

/** Durable, server-originated events broadcast on the project room */
export type RealtimeEvent =
  | { type: 'annotation.created';  annotation: SpatialAnnotation }
  | { type: 'annotation.updated';  annotationId: UUID; patch: Partial<SpatialAnnotation> }
  | { type: 'annotation.deleted';  annotationId: UUID }
  | { type: 'comment.created';     comment: Comment }
  | { type: 'import.progress';     jobId: UUID; stage: string; progress: number }
  | { type: 'import.needs_review'; jobId: UUID; report: ImportReport }
  | { type: 'version.ready';       versionId: UUID; versionNumber: number }
  | { type: 'draft.published';     draftId: UUID; versionId: UUID }
  | { type: 'follow.request';      fromUserId: UUID; toUserId: UUID }; // "follow me" tours

export interface RealtimeEnvelope<E extends RealtimeEvent = RealtimeEvent> {
  id: UUID; projectId: UUID; actorId: UUID; ts: string; seq: number; event: E;
}

export interface ImportReport {
  layers: Array<Pick<BlueprintLayer, 'id' | 'kind' | 'title' | 'scale'>>;
  warnings: Array<{ code: string; message: string; objectId?: UUID; layerId?: UUID }>;
  overallConfidence: number;
}
```

### 2.4 Edge cases & risk mitigation

**4.1 Messy / scanned PDFs**
- Pre-processing: deskew (Hough), denoise, adaptive binarization, remove stamps/signatures (color + detector), crop fold lines and shadows of folded גרמושקה scans.
- Mixed pages: use vectors where present, CV only for raster regions.
- Confidence everywhere; low-confidence regions highlighted in the review UI; never auto-publish below threshold.
- Feedback loop: every user correction is stored as a labeled diff → periodic retraining. This is our data moat.

**4.2 Scale calibration errors**
- Multi-evidence consensus (§1.2 D), plausibility checks (door 0.6–1.2 m, ceiling 2.2–4 m, room areas vs. labels).
- Mandatory 2-point calibration when evidence disagrees.
- Cross-level consistency: all floor plans of one building should share scale; grid axes/columns/stair cores must align between levels (least-squares affine fit) — flags mis-scaled sheets.
- Elevation/section heights (level markers "+3.20") override default ceiling heights.

**4.3 Performance on mobile AR / VR headsets**
- Budgets (targets): Quest 3 ≤ 750k tris visible, ≤ 150 draw calls, 72–90 fps; phones ≤ 500k tris; GLB ≤ 15 MB per level.
- Techniques: per-level chunk streaming; merge static meshes by material; GPU instancing for doors/windows/furniture; meshopt + quantization; KTX2 textures with mip levels; LOD for furniture; frustum + level culling; baked AO instead of realtime shadows on XR; fixed foveation; `three-mesh-bvh` raycasting; `renderer.xr.setFramebufferScaleFactor` adaptive.
- Device capability probe at load → choose quality tier.

**4.4 Other geometry edge cases**
- Non-orthogonal and curved walls (support bulge arcs), split-level floors, mezzanines, double-height spaces (slab holes), sloped roofs (phase 2 — from roof plan + sections), exterior site/balconies/pergolas, multiple buildings on one sheet, mirrored or rotated drawings, north arrow alignment.
- Re-import of a revised permit: ID carry-over mapping preserves annotations.

**4.5 RTL / Hebrew**
- **UI**: `dir="rtl"` per locale, CSS logical properties only (lint rule bans `ml-/mr-/left/right` in app code), mirrored icons where directional, `Intl` for numbers/dates, bidi-isolate user content (`<bdi>`, `dir="auto"` on comment bodies), mixed Hebrew + numbers + units ("3.20 מ'").
- **3D labels**: troika-three-text with bidi; font with Hebrew glyphs (e.g. Heebo / Rubik / Assistant subset).
- **PDF text**: PyMuPDF may return Hebrew in *visual* (reversed) order depending on the producer → detect (dictionary check / char-order heuristic) and normalize with `python-bidi`; handle final-letter forms (ך ם ן ף ץ) and geresh/gershayim (מ"ר, קנ"מ).
- **DXF/DWG text**: legacy `cp1255` codepage (`$DWGCODEPAGE`), `\U+05D0` escapes in MTEXT, SHX Hebrew fonts that store glyphs not Unicode (map known Israeli SHX fonts, else fall back to OCR on rendered text).
- **Search & keyword classifiers**: normalize niqqud, gershayim variants, both Hebrew and English keyword lists.

**4.6 Legal / product risks**
- DWG conversion licensing (ODA terms) — validate before launch.
- Training-data licenses (many floor-plan datasets are non-commercial) — build our own labeled set; customer consent for training in ToS (opt-in).
- Permit drawings contain personal data (owners' names, IDs, parcel) → encryption at rest, region choice, retention policies, Israeli Privacy Protection regulations compliance.

---

## 3. Step-by-step implementation plan (milestones)

Each milestone ends with something demoable and testable. Rough durations assume a small team (2–4 engineers).

| # | Milestone | Scope | Exit criteria / tests |
|---|-----------|-------|----------------------|
| **M0** | Foundations (1–2 wk) | Monorepo (Turborepo + uv), CI, docker-compose dev stack, auth + orgs, projects CRUD, presigned R2 uploads, Drizzle schema v1, he/en RTL shell. | User signs up, creates project, uploads a PDF; CI green; Hebrew UI renders RTL. |
| **M1** | 3D Viewer + Spatial Pins (2–3 wk) | `packages/viewer`: load GLB (hand-made sample), orbit + walk modes, level switcher, BVH picking, create pin → anchor (world + semantic from node extras), comment threads, viewpoints, "go to pin". | Pins persist and reappear exactly; Playwright e2e for create/reply/resolve; 60 fps on mid phone with sample model. |
| **M2** | IR + Scene Builder (2–3 wk) | `packages/schema` (Zod → JSON Schema → pydantic), `packages/scene-builder` (walls with joins, 2D-boolean openings, rooms/slabs, parametric doors/windows), GLB bake worker (gltf-transform), Temporal skeleton. Simple 2D IR editor (move wall endpoints). | Golden IR fixtures → snapshot-tested geometry (tri counts, watertightness, bbox); pins follow a moved wall (semantic anchor proven). |
| **M3** | DXF → IR (2–3 wk) | ezdxf ingest, layer/block mapping, wall pair detection, openings from blocks, rooms via polygonize, scale from INSUNITS, DWG→DXF converter container. Review & Calibrate UI v1. | ≥ 85% wall-length recall on a 20-file CAD test set; end-to-end DXF → walkable model < 60 s. |
| **M4** | Vector PDF single floor plan (3–4 wk) | PyMuPDF vector extraction, Hebrew text normalization, wall/door/window heuristics, scale consensus + 2-point calibration, confidence report. | Test set of 30 real Israeli permit floor plans; scale within 1% after review; median user fix time < 3 min. |
| **M5** | Garmoshka parser (4–6 wk) | Multi-page + multi-region segmentation, sheet classification (rules + detector + vision-LLM), title block extraction, multi-level stacking + grid alignment, heights from sections, raster path (pre-processing + segmentation model + Hebrew OCR). Start labeling pipeline. | Full גרמושקה → multi-storey model; classification accuracy ≥ 90% on test set; raster plans produce reviewable IR. |
| **M6** | WebXR AR/VR (2–3 wk) | `@react-three/xr`: VR walk/teleport on Quest + AVP, AR tabletop + 1:1 placement on Android, pins + comments in XR (ray-pick, voice-to-text optional), USDZ export for iOS Quick Look, quality tiers. | Verified on Quest 3, Android (ARCore), Vision Pro, iPhone Quick Look; perf budgets met. |
| **M7** | Real-time multiplayer & live edits (3–4 wk) | Hocuspocus + Redis, presence (avatars, cameras, laser pointer, follow-me), live comments via RealtimeEvent, collaborative draft editing (Yjs ↔ IR), materials/layout edits, publish → version, version compare, re-import ID carry-over. | 2–10 concurrent users incl. one in VR; conflict tests (concurrent wall edits) converge; pins survive re-import. |
| **M8** | Hardening & business (ongoing) | Roles/sharing links, notifications/email, billing (Stripe), audit log, IFC export (IfcOpenShell), PDF report of issues, observability dashboards, model retraining loop. | Production readiness review. |

**Suggested reorder vs. your sketch:** IR + Scene Builder (M2) comes *before* any parser, because every parser targets it and it's what makes pins survive edits. Light realtime (live comments + presence only) can be pulled forward into M1/M2 cheaply if you want multiplayer in early demos; collaborative *geometry editing* stays in M7.

---

## 4. Open questions for you

1. **Repository**: the current repo (`Synco.android`) is an Android WebView wrapper for Synco. Should the platform live in a **new dedicated repo** (recommended), or in a subfolder here?
2. **Managed vs. self-hosted**: OK with Clerk + Temporal Cloud + (optionally) Liveblocks for speed, or prefer everything self-hostable from day 1?
3. **Primary market**: Israeli permit drawings first (Hebrew, גרמושקה conventions), or international from the start?
4. **Do you have sample files** (DXF/DWG/PDF גרמושקות) we can use as a golden test set? This matters more than any library choice.
5. **AI provider preference** for the vision-LLM step and OCR (cloud APIs vs. on-prem models due to client confidentiality)?
