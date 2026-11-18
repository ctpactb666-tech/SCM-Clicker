# SCM City v28

The street uses shared lightweight articulated 3D character and vehicle meshes in first-person, behind-the-player and overview views. This is stylized procedural geometry, not photorealistic scanned assets.

- Human height and vehicle dimensions share one scale. Walking moves articulated arms and legs from distance travelled; seated, weapon, hit and falling poses use the same model.
- Seven vehicle profiles have rotating wheels, front-wheel steering, lights, mirrors, door handles and hinged driver doors. First-person interiors have model-specific dashboard, seats, steering wheel and driver hands. Entry and exit animate the door and character before accepting the new visual state.
- Buildings have walls, textured facades, roof details, signs, entrance recesses and animated doors. Shops are walkable rooms with validated counters that open existing catalogues. Church, cinema, police and service buildings have visit rooms; reception information does not add movie playback or new financial/service actions.
- Bank ATMs and casino machines still open the existing local applications and return to the room. Existing access, transactions and pending-game guards are preserved.
- The bridge has deck, posts and handrails with ground height shared by camera, models and shot geometry. Benches and traffic signals use the same character scale.
- Floating weapon control: tap to cycle, hold to select directly, drag to reposition. Placement survives reload; rotated mobile coordinates are supported. Keyboard Q and 1–4 are available.
- Firearm aiming uses camera direction with server-authoritative nearest collision volumes and line-of-sight checks. Head damage is 2x, legs 0.75x, body 1x. The client cannot claim a headshot. Confirmed damage drives hit markers, headshot indicators, target flinch/health and falling feedback; predicted recoil is immediate.
- Home furniture respects placement rotation in perspective views. Existing map button and labeled full city map are retained; circular minimap stays hidden.

## Validation

149 Python city/boxing tests and 10 subtests passed, including signed Telegram identity, purchases, balance/access guards, authoritative head/body/leg hits and misses, invalid/forged aim, batch idempotency, wall occlusion, shop/visit entry and return, and driver-side exit.

JavaScript suites passed for production scene/controller rendering, model poses and wheel/door/cockpit geometry, floating weapon input, camera movement/projection, traffic/bench geometry, vehicle headings, bank/casino portal guards, boxing engine/input/UI and slots completion/recovery.

Production GLSL compiled and representative exported scenes rendered with surfaceless EGL/GLES2 on Mesa llvmpipe. The renderer test includes delayed shot acknowledgements and confirms no damage marker appears before the server response. Browser/Android Telegram WebView and device performance were not tested in this environment. Verify these on-device after deployment; local render timings are not Android FPS measurements.

No database migration or bank-setting reset is required. GitHub Actions are intentionally skipped for this update.
