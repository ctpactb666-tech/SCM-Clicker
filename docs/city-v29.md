# SCM City v29 — reference artwork and firearm feedback

This update addresses v28's flat geometric cars/people and the fixed screen-space shooting flash. It does not claim photorealistic 3D assets.

## Visuals

Vehicle exteriors use the existing approved reference atlas in eight camera-relative directions, depth-tested in the world and sized from common vehicle dimensions. These are directional images, not newly authored full 3D car meshes; they retain visible limits when enlarged or rotating between views. Side views animate wheel rims, steering and the driver door. The police sedan has door markings and an animated lightbar. Overview uses the same detailed atlas and physical scale.

Perspective people retain articulated geometry with the male/female front/back/profile photos mapped in the rest pose. Bone movement no longer slides the clothing textures. Outward face selection distinguishes the face from the back of the head. Overview retains detailed segmented character artwork with walking and sitting at the shared 30-unit height.

Cockpits keep model-specific geometric interiors; the generic polygon steering wheel/hands are replaced by the approved photographic wheel and hands, with steering and side-look fade/offset. Dashboard screens use distinct instrumentation/navigation panels. Character meshes still show texture seams and are not scanned, professionally rigged assets.

## Shooting

Pistol and rifle have separate short muzzle flashes, recoil and recovery profiles. The muzzle is derived from the rendered weapon pose and is aligned to the reticle at rest. Pistol slide movement, individual ejected casings, brief smoke, reload lowering, subtle camera kick and differentiated gunshot noise replace the old fixed circular screen flash. The character faces the camera aim when firing.

Damage/headshot feedback remains server-authoritative. New surface rays identify actual facade/roof/ground contact and supply its point/normal; the client draws small impact debris/marks without inventing damage or hits in open air. No ammunition or damage balance changes.

## Validation

151 Python city/boxing tests and 10 subtests passed. Added ground/wall/roof/miss cases and no-damage surface contact. JavaScript suites cover muzzle alignment at three screen sizes, distinct recoil/slide/reload, stale flashes, outward front/back texture selection and rest-pose UVs, alongside production scenes/controllers, camera, weapon controls, WebGL lifecycle, streets, vehicles, portal guards, boxing and slots. Representative production scenes/shaders render through EGL/GLES2. Android Telegram WebView, audio quality and device performance still need on-device verification.

Facade textures now have a 24-million-pixel LRU budget to bound retained memory. No database migration or settings reset. GitHub Actions skipped.
