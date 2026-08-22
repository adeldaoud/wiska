from datetime import datetime
from transcription.base import TranscriptionSegment


class MarkdownWriter:
    @staticmethod
    def format_timestamp(seconds: float) -> str:
        hours = int(seconds // 3600)
        minutes = int((seconds % 3600) // 60)
        secs = int(seconds % 60)
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"

    @staticmethod
    def generate(filename, duration_seconds, segments, speaker_labels, language, model, incomplete=False):
        lines = []
        lines.append(f"# Transcription: {filename}")
        lines.append("")
        lines.append(f"- **Date:** {datetime.now().strftime('%Y-%m-%d')}")
        lines.append(f"- **Duration:** {MarkdownWriter.format_timestamp(duration_seconds)}")
        if speaker_labels:
            unique_speakers = len(set(speaker_labels.values()))
            lines.append(f"- **Speakers:** {unique_speakers} detected")
        lines.append(f"- **Language:** {language}")
        lines.append(f"- **Model:** {model}")
        lines.append("")
        lines.append("## Transcript")
        lines.append("")
        current_speaker = None
        for i, seg in enumerate(segments):
            timestamp = MarkdownWriter.format_timestamp(seg.start)
            if speaker_labels and i in speaker_labels:
                speaker = speaker_labels[i]
                if speaker != current_speaker:
                    lines.append(f"**[{timestamp}] {speaker}:**")
                    current_speaker = speaker
                else:
                    lines.append(f"**[{timestamp}]**")
            else:
                lines.append(f"**[{timestamp}]**")
            lines.append(seg.text)
            lines.append("")
        if incomplete:
            lines.append("[TRANSCRIPTION INCOMPLETE]")
            lines.append("")
        return "\n".join(lines)

    @staticmethod
    def write_to_file(content, output_path):
        with open(output_path, "w", encoding="utf-8") as f:
            f.write(content)
