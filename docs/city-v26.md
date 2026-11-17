# SCM City v26

- Drag an empty part of the city with a mouse or finger to pan the camera. Wheel or two fingers change zoom; **К игроку** restores the normal view. This is a 2.5D overhead camera, not a first-person or 360-degree renderer.
- The minimap opens the full city map. It shows the current view, the player's location, parking areas and a destination. Selecting a parking entry marks a currently free bay.
- Parking outlines, central aisles and driveways use server-owned catalog geometry. Legal parking still stores the vehicle in the garage; bank/game payouts and parking fees are unchanged.
- Walk to the SCM Е-Банк entrance, then to one of its three ATMs. **Действие** opens `/bank`. The separate SCM Банк remains a future service.
- Walk into SCM Casino: three machines open `/slots`, the poker table opens `/poker`, and the games terminal opens `/casino`.
- Apps entered from the city return to the same room position. The room exit returns to the saved street position. Bank/slots pending operations and poker table departure keep their existing completion checks. Existing app access controls still apply.

## Device verification after deployment

Check camera drag/zoom and reset on both normal landscape and Telegram's rotated portrait view. Open the large map, choose a parking bay and drive into it. Enter each room on foot, use every machine, return to the room and leave through the door. Repeat after changing the wallet in the bank or playing a hand/spin. Direct app launches should retain their ordinary exit behavior.

Local validation covers server room/movement/return logic, parking geometry, app return guards, production canvas rendering at three viewport sizes, model headings, camera gestures and inline-controller syntax. It does not replace Android Telegram WebView testing.
