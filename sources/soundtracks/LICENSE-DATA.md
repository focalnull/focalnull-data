# Soundtrack albums — data licence

`albums.json` is written by `scripts/fetch_soundtracks.py` (C153, 10 Dec 2026).

- Album items, titles, record labels, dates and service IDs (P4300 YouTube playlist, P2205 Spotify album,
  P2281 Apple Music album, P436 MusicBrainz release group): **Wikidata, CC0**.
- IDs filled from MusicBrainz release-group URL relations (marked in `filled_from`): **MusicBrainz core
  data, CC0**.
- `playable` is our own check of each YouTube playlist with YouTube's public oEmbed endpoint.

Identifiers only: no artwork, track lists, lyrics or audio are stored.
