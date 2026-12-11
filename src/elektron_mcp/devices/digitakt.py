"""Elektron Digitakt (original, not Digitakt II).

Quirks that distinguish it from the Digitakt II:
- 8 audio tracks, plus 8 separate MIDI tracks (II has 16 audio tracks)
- 1 LFO per track (II has 3)
- No Chorus effect
- Volume is CC 7 and Pan is CC 10; Delay/Reverb sends live in the AMP page
"""

import asyncio
from typing import Annotated

from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from elektron_mcp import clock, drive, midifile
from elektron_mcp.clock import note_event
from elektron_mcp.device import DeviceSpec, parse_parameters
from elektron_mcp.devices.digitakt_cc import get_param_name
from elektron_mcp.devices.digitakt_params import PARAMETER_MAP, get_parameters_by_category
from elektron_mcp.midi import note_name
from elektron_mcp.server import (
    PLAYS,
    SETS,
    WRITES,
    Bars,
    Bpm,
    Channel,
    DeviceServer,
    MidiValue,
    Note,
    Row,
    SendStop,
    Velocity,
    bar_progress,
    build_server,
)

TRACK_COUNT = 8

# Trig NRPN pages: the LSB is the step index, the MSB selects which attribute.
TRIG_NOTE_MSB = 3
TRIG_VELOCITY_MSB = 4
TRIG_LENGTH_MSB = 5

Track = Annotated[int, Field(ge=1, le=TRACK_COUNT, description=f"Track number (1-{TRACK_COUNT}).")]
Step = Annotated[int, Field(ge=1, le=64, description="Step number (1-64).")]
TrigChannel = Annotated[int, Field(ge=0, le=16, description="MIDI channel. 0 uses the track's own channel.")]


def register_tools(device: DeviceServer) -> None:
    """Add the tools that only make sense on a sample-triggering Digitakt."""
    connection = device.connection

    # ---------------------------------------------------------------- triggers

    @device.tool(PLAYS)
    async def trigger_track(
        track: Track,
        velocity: Velocity = 100,
        duration: Annotated[float, Field(ge=0, le=30, description="Seconds to hold the note.")] = 0.1,
        channel: Annotated[Channel, Field(description="MIDI channel. Default is the AUTO channel.")] = 1,
    ) -> str:
        """Fire a one-shot sample on a Digitakt track.

        Convenience wrapper: tracks 1-8 are MIDI notes 0-7.
        """
        ch = channel - 1
        note = track - 1

        connection.note_on(note, velocity, ch)
        device.log_note_on(note, velocity, ch)
        try:
            await asyncio.sleep(duration)
        finally:
            connection.note_off(note, ch)
            device.log_note_off(note, ch)

        return f"Triggered Track {track} (note {note}, velocity {velocity}) on channel {channel} for {duration}s"

    # ------------------------------------------------------------------- trigs

    def _set_trig(msb: int, track: int, step: int, value: int, channel: int, label: str) -> None:
        # Channel 0 means "use the track's own channel", which is the usual setup.
        ch = (channel if channel > 0 else track) - 1
        connection.nrpn(msb, step - 1, value, ch)
        connection.log_nrpn(msb, step - 1, value, ch, f"Trig {step} {label}")

    @device.tool(SETS)
    def set_trig_note(
        track: Track,
        step: Step,
        note: Note,
        channel: TrigChannel = 0,
    ) -> str:
        """Set which note a sequencer step plays."""
        _set_trig(TRIG_NOTE_MSB, track, step, note, channel, "Note")
        return f"Set Track {track} Step {step} note to {note} ({note_name(note)})"

    @device.tool(SETS)
    def set_trig_velocity(
        track: Track,
        step: Step,
        velocity: Annotated[MidiValue, Field(description="Velocity. 0 = accent off, 127 = full accent.")],
        channel: TrigChannel = 0,
    ) -> str:
        """Set the velocity of a sequencer step."""
        _set_trig(TRIG_VELOCITY_MSB, track, step, velocity, channel, "Velocity")
        return f"Set Track {track} Step {step} velocity to {velocity}"

    @device.tool(SETS)
    def set_trig_length(
        track: Track,
        step: Step,
        length: Annotated[MidiValue, Field(description="Length. Higher is longer.")],
        channel: TrigChannel = 0,
    ) -> str:
        """Set the note length of a sequencer step."""
        _set_trig(TRIG_LENGTH_MSB, track, step, length, channel, "Length")
        return f"Set Track {track} Step {step} length to {length}"

    @device.tool(SETS)
    def reset_velocities(
        track: Track,
        steps: Annotated[int, Field(ge=1, le=64, description="How many steps to reset.")] = 16,
        velocity: Annotated[MidiValue, Field(description="Velocity to write to every step.")] = 100,
        channel: TrigChannel = 0,
    ) -> str:
        """Flatten every step's velocity on a track to one value."""
        for step in range(1, steps + 1):
            _set_trig(TRIG_VELOCITY_MSB, track, step, velocity, channel, "Velocity")
        device.logger.info(f"🔄 Reset Track {track} velocities (steps 1-{steps}) to {velocity}")
        return f"Reset Track {track} steps 1-{steps} velocities to {velocity}"

    # ---------------------------------------------------------------- playback

    @device.tool(PLAYS)
    async def play_pattern_with_tracks(
        ctx: Context,
        triggers: Annotated[
            list[Row], Field(description=f"Triggers as [beat, track, velocity]. Track is 1-{TRACK_COUNT}.")
        ],
        bars: Bars = 4,
        bpm: Bpm = 120,
        send_stop: SendStop = True,
    ) -> str:
        """Play a drum pattern of track triggers, locked to MIDI clock.

        Beat positions are quarter notes: 0 is the downbeat, 1 is beat 2.
        """
        events = [
            note_event(
                beat=row[0],
                note=int(row[1]) - 1,
                velocity=int(row[2]) if len(row) > 2 else 100,
                channel=0,
            )
            for row in triggers
        ]
        device.history.tracks = {"bpm": bpm, "triggers": triggers}

        device.logger.info(f"▶️  PLAY PATTERN: {bars} bars @ {bpm} BPM, {len(triggers)} triggers")
        await clock.play(connection, events, bars=bars, bpm=bpm, send_stop=send_stop, progress=bar_progress(ctx))
        return f"Played {bars} bars at {bpm} BPM with {len(triggers)} track triggers"

    @device.tool(WRITES)
    def save_last_pattern(
        filename: Annotated[str, Field(description="Output filename; .mid is added if missing.")],
    ) -> str:
        """Save the most recently played track pattern to a MIDI file."""
        tracks = device.history.tracks
        if not tracks:
            raise ToolError("No pattern has been played yet. Use play_pattern_with_tracks first.")

        path = device.storage.recording_path(filename)
        notes = [[row[0], int(row[1]) - 1, row[2] if len(row) > 2 else 100, 0.1] for row in tracks["triggers"]]
        count = midifile.write_notes(path, bpm=tracks["bpm"], notes=notes, channel=0, track_name="Drums")
        return f"Saved pattern to {path} ({count} triggers at {tracks['bpm']} BPM)"

    @device.tool(PLAYS)
    async def play_pattern_with_tracks_and_melody(
        ctx: Context,
        track_triggers: Annotated[
            list[Row] | None, Field(description="Triggers as [beat, track, velocity, note?].")
        ] = None,
        melody_notes: Annotated[
            list[Row] | None, Field(description="Melody as [beat, note, velocity, duration_sec].")
        ] = None,
        bars: Bars = 4,
        bpm: Bpm = 120,
        channel: Annotated[Channel, Field(description="MIDI channel for the melody.")] = 1,
        midi_start_at_beat: Annotated[float, Field(ge=0, description="Delay MIDI Start until this beat.")] = 0,
        preroll_bars: Annotated[int, Field(ge=0, description="Bars of count-in before the melody enters.")] = 0,
        send_stop: SendStop = True,
    ) -> str:
        """Play drums and a melody together.

        Each trigger goes out on its own track's channel; the melody uses `channel`.
        """
        track_triggers = track_triggers or []
        melody_notes = melody_notes or []
        preroll_beats = preroll_bars * 4

        events = [
            note_event(
                beat=row[0],
                note=int(row[3]) if len(row) > 3 else int(row[1]) - 1,
                velocity=int(row[2]) if len(row) > 2 else 100,
                channel=int(row[1]) - 1,
            )
            for row in track_triggers
        ]
        events += [
            note_event(
                beat=row[0] + preroll_beats,
                note=int(row[1]),
                velocity=int(row[2]) if len(row) > 2 else 100,
                duration=float(row[3]) if len(row) > 3 else 0.1,
                channel=channel - 1,
            )
            for row in melody_notes
        ]

        await clock.play(
            connection,
            events,
            bars=bars,
            bpm=bpm,
            send_stop=send_stop,
            start_at_beat=midi_start_at_beat,
            progress=bar_progress(ctx),
        )
        return f"Played {bars} bars at {bpm} BPM with {len(track_triggers)} triggers + {len(melody_notes)} melody notes"

    # ----------------------------------------------------------- storage

    drive.register_sound_tools(device)
    drive.register_sample_tools(device)

    @device.mcp.prompt(title="New kit")
    def new_kit(
        style: Annotated[str, Field(description="Genre or feel to audition with, e.g. 'boom bap 90 BPM'.")] = "",
    ) -> str:
        """Shuffle a fresh drum kit from the project's samples and audition it."""
        feel = f" in a {style} style" if style else ""
        return (
            "Bootstrap a new Digitakt kit. First call bootstrap_kit with dry_run=true and show me the picks "
            "as a table of track, role and sample. If a role came up empty, look on the +Drive with list_drive "
            "and suggest a sample I could load with load_sample. Then apply the kit, trigger each changed "
            f"track once, and play a 2-bar pattern that uses them{feel}. Keep the 'was slot' numbers so we "
            "can undo."
        )

    @device.mcp.prompt(title="Load a Cipher pack")
    def load_cipher_pack(
        pack_folder: Annotated[str, Field(description="Local folder of WAVs, e.g. path/to/cipher/exports/<pack>.")],
    ) -> str:
        """Upload a Cipher sample pack to the +Drive and put a few of its sounds on tracks."""
        return (
            f"Upload the samples in {pack_folder} to the +Drive under /cipher with upload_samples, keeping one "
            "folder per song. Then pick a drum loop, a bass sample and one other phrase from what you uploaded, "
            "load them onto tracks 3, 5 and 8 with load_sample, and play 2 bars so I can hear them. Cipher names "
            "files by role and length, like 'drum loop 2bar 89bpm', so match the BPM to the loop."
        )


SPEC = DeviceSpec(
    slug="digitakt",
    display_name="Digitakt",
    port_name="Elektron Digitakt",
    track_count=TRACK_COUNT,
    trigger_notes=True,
    pattern_aliases={
        "kick": "t1",
        "snare": "t2",
        "tom": "t3",
        "clap": "t4",
        "cowbell": "t5",
        "hat": "t6",
        "openhat": "t7",
        "cymbal": "t8",
    },
    parameters=parse_parameters(PARAMETER_MAP),
    categories=get_parameters_by_category(),
    nrpn_name_lookup=get_param_name,
    register_tools=register_tools,
    notes=(
        "Digitakt (original): 8 audio tracks on channels 1-8, 8 MIDI tracks, 1 LFO per track, no Chorus. "
        "Notes 0-7 trigger tracks 1-8; notes 12-84 play the active track chromatically."
    ),
)


def main() -> None:
    """Console entry point for `digitakt-mcp`."""
    device = build_server(SPEC)
    device.connection.autoconnect = True
    device.mcp.run()
