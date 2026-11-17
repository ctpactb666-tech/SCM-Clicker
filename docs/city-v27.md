# SCM City v27

## Camera and controls

The **Вид** button cycles Overview → First person → Behind the player → Overview. New installations start behind the player; the last selected mode is saved on the device. V or F5 performs the same action on desktop. The button has a 44 px touch target. Swiping or dragging an empty part of the scene turns the perspective camera; the left joystick moves relative to its direction. The camera follows vehicle turns. **К игроку** recenters it. No pinch gesture is needed to switch views.

First person shows hands, the equipped weapon, or hands on a steering wheel. Local attacks produce immediate visual feedback. The eye height lowers when seated or driving. The third-person camera moves closer near walls. The overview retains its original pan/zoom behavior. Homes, shops, council and boxing retain their dedicated views.

Perspective mode uses actual projected world geometry, WebGL depth testing, near/far clipping and perspective-correct texture coordinates. People and vehicles use detailed directional sprites, rather than animated 3D meshes. Cars have eight headings per model; character limbs retain their existing distance-driven animation and clothing colors. This is a lightweight Mini App renderer, not a photorealistic 3D engine.

## City presentation and navigation

- The circular minimap is hidden. Current location appears at the top. **Карта** opens the labeled city map with POI icons, category filters, pan, zoom, the player, facing direction and selected destination.
- Map parking selections resolve to a currently free bay, checked again when the user marks it. A full parking area cannot be selected as an available space. Existing server parking rules and fees still apply.
- New raster art covers the male/female characters, compact/sedan/sport/G-Class/GT-R/hyper cars, first-person hands/weapons/driving, and casino/E-Bank/fuel/clothing frontages. Police cars retain a colored roof light bar.
- Perspective includes the park, pond and bridge, sports court, Ferris wheel, fuel forecourt, and the existing bank/casino rooms. App launch/return guards and wallet operations are unchanged.
- Traffic signals now have world-space foundations, full-height posts, raised three-light housings and pedestrian displays. Bases sit outside the asphalt at actual intersection corners. The same geometry is used in both views; signal phases match the existing server's 36-second traffic cycle.
- Benches now have wooden seat/back slats, legs and armrests. The seat surface and seated pelvis share a 14-unit height; shoes remain at ground level. Moving clears the local seated drawing immediately. **Действие** seats the player and **Встать** uses the existing validated stand action; the 5% health-per-minute rule remains intact.

WebGL groups visible surfaces by texture/color to reduce draw calls. Art, floor tiles and GPU textures have bounded caches. Overview street furniture is rasterized once and reused. WebGL context loss switches to a software view; restoration recreates the GPU renderer. The software view is a compatibility fallback with lower visual/performance fidelity.

## Validation

- 140 isolated Python city/boxing tests pass, including sit/stand, healing, movement, ownership, wallet and bank/casino app-return behavior.
- JavaScript suites cover camera gestures and movement direction, 3D projection/rays/clipping, wall avoidance, real atlas loading, map labels/filters/free parking, signal phases and fixture geometry, WebGL batching/texture reuse/context recovery, boxing input/engine/UI, portal guards and slot completion/recovery.
- The production scene/controller is rendered with the real raster assets at landscape sizes, in all camera modes, both venues, while seated and while driving. Intersection signal foundations are checked against the actual road geometry.
- `tests/render_city_gles.py` optionally renders exported scene fixtures through surfaceless EGL/GLES2 using the production GLSL shaders. Locally compiled/linked and rendered successfully on Mesa llvmpipe, including first/third person, both rooms, intersection signals and seated front/side/back views. This verifies shaders and scene geometry; it does not constitute a browser or Android performance test.
- GitHub Actions are intentionally skipped. Android Telegram WebView remains a post-deployment device check.

After updating Bothost, reopen SCM City. Check all three camera modes, touch look while walking and driving, portrait rotation, entering each room, launching/returning from apps, map markers, red/amber/green transitions, and sitting/standing on several benches.

## Art provenance

All four new WebP atlases were produced through image generation for this game; no third-party game art was copied. Source PNGs were retained during authoring; runtime versions use WebP.

| Runtime atlas | Creation mode and prompt summary |
| --- | --- |
| `characters-v27.webp` | Generate: two detailed neutral-clothed adults, front/back/right/left, 4×2 transparent atlas. |
| `vehicles-v27.webp` | Generate then remove background: six recognizable vehicle classes, eight consistent headings, 8×6 transparent neutral-paint atlas. |
| `first-person-v27.webp` | Generate: first-person fists, pistol, rifle and steering-wheel hands, 2×2 transparent atlas. |
| `facades-v27.webp` | Generate: straight-on SCM Casino, E-Bank, fuel and clothing facades, 2×2 atlas. |

Camera interaction reference: [Minecraft camera documentation](https://learn.microsoft.com/en-us/minecraft/creator/documents/camerasystem/cameracommandintroduction?view=minecraft-bedrock-stable). Vehicle silhouette references: official Mercedes-Benz G-Class and Nissan GT-R manufacturer material; no manufacturer photographs are bundled.
