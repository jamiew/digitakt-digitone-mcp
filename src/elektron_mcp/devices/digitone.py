"""Elektron Digitone (original, not Digitone II).

Quirks that distinguish it from the Digitakt:
- 4 synth tracks rather than 8 sample tracks
- 4-operator FM synthesis (operators C, A, B1, B2)
- 8 voices shared across the tracks, so tracks are polyphonic
- 2 LFOs per track, and it has a Chorus effect
"""

import asyncio
from typing import Annotated, Literal

from pydantic import Field

from elektron_mcp import drive
from elektron_mcp.device import DeviceSpec, parse_parameters
from elektron_mcp.devices.digitone_cc import ChorusCC, Syn1CC, Syn2CC, get_param_name
from elektron_mcp.devices.digitone_params import PARAMETER_MAP, get_parameters_by_category
from elektron_mcp.midi import note_name
from elektron_mcp.server import PLAYS, SETS, Channel, DeviceServer, MidiValue, Note, Velocity, build_server

TRACK_COUNT = 4
VOICE_COUNT = 8
FX_CHANNEL = 9

TrackChannel = Annotated[
    Channel, Field(description=f"MIDI channel. Tracks 1-{TRACK_COUNT} listen on channels 1-{TRACK_COUNT}.")
]
Level = MidiValue

# How the four operators (C, A, B1, B2) are routed in each algorithm.
ALGORITHM_DESCRIPTIONS = {
    1: "[B2→B1→A→C] Full cascade, deepest modulation",
    2: "[B2→B1→C, A→C] Two modulators into carrier",
    3: "[B2→B1, A→C] Branch: A modulates C, B chain separate",
    4: "[B2→B1→C, A] A is carrier, B chain modulates C",
    5: "[B2→C, B1→C, A→C] Three modulators into one carrier",
    6: "[B2→C, B1, A→C] Two modulators into C, B1 carrier",
    7: "[B2→C, B1, A] Three carriers, one modulator",
    8: "[B2, B1, A, C] All carriers, no modulation (organ/additive)",
}


def register_tools(device: DeviceServer) -> None:
    """Add the FM synthesis and polyphony tools unique to the Digitone."""
    connection = device.connection

    @device.tool(PLAYS)
    async def play_chord(
        notes: Annotated[list[Note], Field(min_length=1, description="MIDI notes, e.g. [60, 64, 67] for C major.")],
        velocity: Velocity = 100,
        duration: Annotated[float, Field(ge=0, le=30, description="Seconds to hold the chord.")] = 0.5,
        channel: TrackChannel = 1,
    ) -> str:
        """Play simultaneous notes. The Digitone shares 8 voices across its 4 tracks."""
        ch = channel - 1
        pitches = list(notes)

        for note in pitches:
            connection.note_on(note, velocity, ch)
            device.log_note_on(note, velocity, ch)

        try:
            await asyncio.sleep(duration)
        finally:
            for note in pitches:
                connection.note_off(note, ch)

        names = ", ".join(note_name(n) for n in pitches)
        return f"Played chord [{names}] vel={velocity} ch={channel} for {duration}s"

    @device.tool(SETS)
    def set_algorithm(
        algorithm: Annotated[int, Field(ge=1, le=8, description="Algorithm number (1-8).")],
        channel: TrackChannel = 1,
    ) -> str:
        """Choose the FM algorithm, i.e. how the four operators modulate each other.

        Lower numbers are deeper modulation chains; 8 is all carriers (organ-like).
        """
        ch = channel - 1
        value = algorithm - 1  # The CC is 0-indexed while the display is 1-indexed.
        connection.cc(Syn1CC.ALGORITHM, value, ch)
        connection.log_cc(Syn1CC.ALGORITHM, value, ch, "Algorithm")

        return f"Set algorithm {algorithm} on channel {channel}: {ALGORITHM_DESCRIPTIONS[algorithm]}"

    @device.tool(SETS)
    def set_ratios(
        ratio_c: Annotated[Level | None, Field(description="Carrier C ratio. Integer ratios set pitch.")] = None,
        ratio_a: Annotated[Level | None, Field(description="Operator A ratio. Non-integer is metallic.")] = None,
        ratio_b: Annotated[Level | None, Field(description="Operator B ratio. Applies to both B1 and B2.")] = None,
        channel: TrackChannel = 1,
    ) -> str:
        """Set operator frequency ratios.

        1:1 is saw-like, 2:1 square-like, 3:1 a narrow pulse; non-integer ratios give
        bells and metallic timbres.
        """
        ch = channel - 1
        settings = [
            (ratio_c, Syn1CC.RATIO_C, "C"),
            (ratio_a, Syn1CC.RATIO_A, "A"),
            (ratio_b, Syn1CC.RATIO_B_MSB, "B"),
        ]

        applied = []
        for value, cc, label in settings:
            if value is None:
                continue
            connection.cc(cc, value, ch)
            connection.log_cc(cc, value, ch, f"Ratio {label}")
            applied.append(f"{label}={value}")

        if not applied:
            return "No ratios specified"
        return f"Set ratios {', '.join(applied)} on channel {channel}"

    @device.tool(SETS)
    def set_operator_levels(
        a_level: Annotated[Level | None, Field(description="Operator A modulation depth.")] = None,
        b_level: Annotated[
            Level | None, Field(description="Operator B modulation depth. Applies to B1 and B2.")
        ] = None,
        channel: TrackChannel = 1,
    ) -> str:
        """Set modulation index per operator. Higher values are brighter and harsher."""
        ch = channel - 1
        settings = [(a_level, Syn2CC.A_LEVEL, "A"), (b_level, Syn2CC.B_LEVEL, "B")]

        applied = []
        for value, cc, label in settings:
            if value is None:
                continue
            connection.cc(cc, value, ch)
            connection.log_cc(cc, value, ch, f"{label} Level")
            applied.append(f"{label}={value}")

        if not applied:
            return "No levels specified"
        return f"Set operator levels {', '.join(applied)} on channel {channel}"

    @device.tool(SETS)
    def set_operator_envelope(
        operator: Annotated[Literal["A", "B"], Field(description="B covers both B1 and B2.")],
        attack: Annotated[Level | None, Field(description="Attack time.")] = None,
        decay: Annotated[Level | None, Field(description="Decay time.")] = None,
        end: Annotated[Level | None, Field(description="End level: the level held after decay.")] = None,
        level: Annotated[Level | None, Field(description="Peak modulation depth.")] = None,
        channel: TrackChannel = 1,
    ) -> str:
        """Shape how an operator's modulation depth changes over time."""
        ch = channel - 1
        if operator == "A":
            ccs = (Syn2CC.A_ENV_ATTACK, Syn2CC.A_ENV_DECAY, Syn2CC.A_ENV_END, Syn2CC.A_LEVEL)
        else:
            ccs = (Syn2CC.B_ENV_ATTACK, Syn2CC.B_ENV_DECAY, Syn2CC.B_ENV_END, Syn2CC.B_LEVEL)

        applied = []
        for value, cc, label in zip((attack, decay, end, level), ccs, ("attack", "decay", "end", "level"), strict=True):
            if value is None:
                continue
            connection.cc(cc, value, ch)
            connection.log_cc(cc, value, ch, f"Op {operator} {label}")
            applied.append(f"{label}={value}")

        if not applied:
            return "No envelope parameters specified"
        return f"Set operator {operator} envelope: {', '.join(applied)} on channel {channel}"

    @device.tool(SETS)
    def set_chorus(
        depth: Annotated[Level | None, Field(description="Chorus depth.")] = None,
        speed: Annotated[Level | None, Field(description="Chorus speed.")] = None,
        hp: Annotated[Level | None, Field(description="High-pass filter.")] = None,
        width: Annotated[Level | None, Field(description="Stereo width.")] = None,
        mix: Annotated[Level | None, Field(description="Mix level.")] = None,
        channel: Annotated[Channel, Field(description="FX channel.")] = FX_CHANNEL,
    ) -> str:
        """Set the chorus effect. The Digitakt has no chorus; this is Digitone-only."""
        ch = channel - 1
        settings = [
            (depth, ChorusCC.DEPTH_MSB, "depth"),
            (speed, ChorusCC.SPEED_MSB, "speed"),
            (hp, ChorusCC.HP, "hp"),
            (width, ChorusCC.WIDTH, "width"),
            (mix, ChorusCC.MIX, "mix"),
        ]

        applied = []
        for value, cc, label in settings:
            if value is None:
                continue
            connection.cc(cc, value, ch)
            connection.log_cc(cc, value, ch, f"Chorus {label}")
            applied.append(f"{label}={value}")

        if not applied:
            return "No chorus parameters specified"
        return f"Set chorus: {', '.join(applied)} on channel {channel}"

    drive.register_sound_tools(device)

    @device.mcp.prompt(title="New sounds")
    def new_sounds(
        style: Annotated[str, Field(description="Genre or feel, e.g. 'dub techno', 'lo-fi house'.")] = "",
    ) -> str:
        """Build four fresh FM patches: keys, bass, lead and texture on tracks 1-4, then audition them."""
        feel = f" for {style}" if style else ""
        return (
            f"Make four new Digitone sounds{feel}, one per track, with randomized values inside these ranges "
            "(raw 0-127). Track 1 keys: algorithm 1-2, short op_a_decay, medium amp_decay, harmonic ratios. "
            "Track 2 bass: algorithm 1, low fm_ratio_c and fm_ratio_a, high-ish op_b_level with short op_b_decay, "
            "filter_cutoff 40-60. Track 3 lead: algorithm 2-4, a little fm_feedback, medium amp_attack, "
            "some delay_send. Track 4 texture/pad: algorithm 5-8, amp_attack 90+, amp_release 100+, some "
            "chorus_send, a slow deep LFO. Play a short phrase on each track after setting it, then tell me what "
            "you set so I can keep or redo each one. If I'd rather start from saved sounds, list_sounds shows the pool."
        )


SPEC = DeviceSpec(
    slug="digitone",
    display_name="Digitone",
    port_name="Elektron Digitone",
    track_count=TRACK_COUNT,
    trigger_notes=False,
    pattern_aliases={"keys": "ch1", "bass": "ch2", "lead": "ch3", "texture": "ch4"},
    parameters=parse_parameters(PARAMETER_MAP),
    categories=get_parameters_by_category(),
    nrpn_name_lookup=get_param_name,
    register_tools=register_tools,
    notes=(
        f"Digitone (original): {TRACK_COUNT} FM synth tracks on channels 1-{TRACK_COUNT}, "
        f"{VOICE_COUNT} shared voices, 2 LFOs per track, Chorus on FX channel {FX_CHANNEL}. "
        "All tracks play chromatically."
    ),
)


def main() -> None:
    """Console entry point for `digitone-mcp`."""
    device = build_server(SPEC)
    device.connection.autoconnect = True
    device.mcp.run()
