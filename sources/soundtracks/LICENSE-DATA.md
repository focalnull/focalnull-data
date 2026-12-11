# Soundtrack albums — data licence

`albums.json` is written by `scripts/fetch_soundtracks.py` (C153, 10 Dec 2026).

- Album items, titles, record labels, dates and service IDs (P4300 YouTube playlist, P2205 Spotify album,
  P2281 Apple Music album, P436 MusicBrainz release group): **Wikidata, CC0**.
- IDs filled from MusicBrainz release-group URL relations (marked in `filled_from`): **MusicBrainz core
  data, CC0**.
- `playable` is our own check of each YouTube playlist with YouTube's public oEmbed endpoint.

Identifiers only: no artwork, track lists, lyrics or audio are stored.

## songs.json (C247, 11 Dec 2026)

Hand-kept list of official soundtrack songs on YouTube, one entry per video: the game's Wikidata ID, the YouTube video ID, the song and artist names (facts), the uploading channel and its role (game, studio, publisher, artist or label), the date added and a note saying how it was checked. Written by FocalNull (Vic and Claude); facts only, no lyrics or descriptions copied. The videos themselves stay on YouTube under their owners' terms and are only linked or embedded with YouTube's own player.
