"""Named delivery presets for the existing Gemini Live voices.

A preset is resolved before building the API request: the service receives only
a supported voice name. No recorded character voice or extra audio engine.
"""
JARVIS_VOICE = "JARVIS"
BUILTIN_VOICES = ("Charon", "Puck", "Kore", "Fenrir", "Aoede")
AVAILABLE_VOICES = (JARVIS_VOICE, *BUILTIN_VOICES)

_JARVIS_DIRECTION = (
    "[SPEECH DELIVERY]\n"
    "Use a composed, resonant male delivery in a comfortable lower-middle register. "
    "For English, use a clear contemporary British accent, precise consonants, "
    "and a measured conversational pace. Vary the intonation naturally, with "
    "brief pauses at clause boundaries and understated warmth. Sound attentive "
    "and assured rather than theatrical, breathy, excited or mechanically flat. "
    "Keep short acknowledgements crisp. Do not add artificial radio effects, "
    "vocal sound effects or spoken stage directions. Continue matching the "
    "user's language; in other languages use natural pronunciation and retain "
    "the same calm delivery. This direction affects how you speak, not what "
    "you claim, which tools you use, or when you wait for their results."
)


def resolve_voice(name: str) -> tuple[str, str]:
    """Return (provider voice, optional delivery instruction)."""
    if name == JARVIS_VOICE:
        return "Charon", _JARVIS_DIRECTION
    return (name if name in BUILTIN_VOICES else "Charon"), ""


def voice_description(name: str) -> str:
    if name == JARVIS_VOICE:
        return "British · calm and precise. JARVIS-inspired delivery using Gemini Live, not an actor recording."
    return "Gemini Live voice. Applies after saving; your other speech providers keep their own voice settings."
