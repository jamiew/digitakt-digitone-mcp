# Elektron MIDI MCP — status and plan

## Open work

### High priority

- [ ] **Verify on real hardware.** Partly done on a Digitakt over USB (Oct 2026): stdio
      server connects, `trigger_track` and a 2-bar `play_pattern_with_tracks` play, progress
      arrives per bar, and cancelling `play_with_clock` mid-run sends Stop. Not yet heard:
      the looping-event modulo path, `start_at_beat`, and anything on a Digitone.
- [ ] **Generate parameter maps from [`pencilresearch/midi`](https://github.com/pencilresearch/midi)**
      instead of maintaining them by hand. Their CSVs cover the whole Elektron line with
      `cc_msb`/`cc_lsb`/`nrpn_msb`/`nrpn_lsb`/min/max/default plus an `orientation` field
      (0-based vs centered) that hand-rolled maps usually get wrong. This is the single
      highest-leverage change available: it would fix 14-bit CC pairs, add value ranges
      we currently lack, and make Digitakt II / Syntakt / Analog Rytm nearly free.
- [ ] **Cross-check the existing maps** against that database before trusting them.
- [x] **Storage bridge v1, on `elektroid-cli`.** `elektroid.py` wraps the CLI and parses
      its output, `drive.py` has the tools, `kit.py` guesses drum roles from names.
      Tools: `list_drive`, `list_sample_slots`, `load_sample`, `upload_samples`,
      `bootstrap_kit`, `list_sounds`. There's also a `midi://digitakt/kit` resource, plus
      prompts `new_kit`, `load_cipher_pack` and (Digitone) `new_sounds`.

      Tried on a Digitakt (OS 1.52A, Oct 2026) with the MCP server holding the same MIDI
      port: listing works, and `bootstrap_kit` put a kick, snare, break, hats and crash on
      tracks, which then played. Afterwards every track was set back to its original slot.
      Found on the way:
      - **The AUTO channel wins.** A sample-slot CC on channel 1 moved the *active* track
        (4), not track 1, because channel 1 is also this unit's AUTO channel. The tools now
        read the tracks back and warn when a track didn't change.
      - Each `harness call` starts a new server. Launching several back to back once failed
        with a CoreMIDI "error creating client" (-304) from rtmidi. It was transient.
      - Not yet tried on hardware: `upload_samples`, and `load_sample` with a local or
        not-yet-loaded file. Both write to the +Drive (the latter via `/incoming`).
- [ ] **Native SysEx storage backend.** Elektron's file protocol has a "load this +Drive
      path into slot N, for track T" request (`0x19` in elektroid's `elektron.c`). It would
      remove the `/incoming` copies, and it addresses the track directly, which avoids the
      AUTO channel problem. It goes behind the same `Elektroid` methods, and the
      `elektroid-cli` dependency then becomes optional.
- [ ] **More MCP surface for storage:** a `midi://digitakt/drive/{path}` resource template,
      and completions for +Drive paths and slot numbers in prompt arguments. Leave out:
      elicitation (annotations already let clients ask), sampling and roots (deprecated
      in the 2026-07-28 spec), and audio blobs in resources (models can't listen).

### Medium

- [ ] **Display-value ↔ MIDI-value scaling.** Tools currently speak raw 0–127. Elektron
      screens show ratios (0.25–16.0), dB, ms, and enum names.
      [`mcp-midi-control`](https://github.com/TheAndrewStaker/mcp-midi-control) makes a
      good case that tools should take and return what's on the front panel.
      `zerubeus/elektron-mcp` has the only public Digitone scaling tables.
- [ ] **Consolidate the playback tools.** Five `play_*` tools now share one engine and
      differ mostly in argument shape; they could likely collapse to two, cutting ~1k
      tokens per server.
- [ ] **Connection resilience.** Reconnect when the device is power-cycled instead of
      failing until restart.

### Low / future

- [ ] **Digitakt II and Digitone II** as additional specs, once maps are generated.
- [ ] **SysEx pattern dumps** — read/write patterns from device memory.
      [`mzero/elk-herd`](https://github.com/mzero/elk-herd) (BSD-2) documents the struct
      layouts per OS version and is the most authoritative public source; its author was
      given Elektron's actual headers. Covers Digitakt and Digitakt II, not Digitone.
- [ ] **Hardware-backed arrangement visualizer and control surface.** The pattern player
      now publishes live events through `midi://<device>/live`; add observed hardware
      transport plus cached pattern dumps over a local WebSocket. Refresh dumps only at
      stable boundaries and label observed, cached, and inferred state separately.
- [ ] **Safe Song Mode read/write.** Song Mode lives inside the proprietary compressed
      project payload rather than the documented per-pattern SysEx. Add it only after
      round-trip fixtures prove row length, repeat, mute, tempo, and stop markers.
- [ ] **Chorus map disagreement on the Digitone.** `set_chorus` sends CCs from
      `ChorusCC`, while `set_parameter("chorus_mix")` sends NRPNs from `ChorusParams`. At
      most one is right for the mk1; check on hardware.
- [ ] **Run `python -m harness digitone test` on a Digitone.** The Digitone scenarios have
      only run in `--dry-run`.
- [x] **Publish to PyPI** as `digitakt-digitone-mcp` (`uvx digitakt-digitone-mcp digitakt`,
      no clone). Releases also list both servers in the MCP Registry.
- [ ] Kit / sound-lock parameters.

## Notes on the ecosystem

The Elektron-MCP space is close to empty. A survey found only three public MCP servers
touching Elektron gear, one of which is this project's upstream. The useful prior art is
in parameter *data* and architecture, not in servers to reuse — hence the plan above.
Full list of what was surveyed is in the README's credits section.
