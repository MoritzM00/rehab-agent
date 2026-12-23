from pathlib import Path

from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        gemini_api_key="test-key",
        gemini_model_id="gemini-2.5-pro",
        data_dir=tmp_path / "data",
        youtube_api_key="yt-test-key",
    )


def _seed_paper_and_video(db: RehabDatabase) -> None:
    db.cache_paper(
        {
            "pmid": "39045713",
            "doi": "10.1000/test",
            "title": "Dutch guideline on patellar tendinopathy",
            "authors": "van der Vlist AC",
            "journal": "Br J Sports Med",
            "pub_year": "2025",
            "pub_types": "Practice Guideline",
            "abstract": "Progressive tendon loading.",
            "url": "https://pubmed.ncbi.nlm.nih.gov/39045713/",
        }
    )
    db.cache_video(
        {
            "video_id": "abc12345678",
            "title": "Spanish Squat Isometric Demo",
            "channel_id": "UCe3rehab000000000000001",
            "channel_title": "E3 Rehab",
            "published_at": "2025-01-01T00:00:00Z",
            "description": "How to perform the Spanish squat for patellar tendinopathy.",
            "duration_seconds": 180,
            "url": "https://www.youtube.com/watch?v=abc12345678",
            "transcript": "",
            "transcript_language": "",
            "extracted_citations": [],
            "chapters": [
                {
                    "seconds": 30,
                    "time": "0:30",
                    "title": "Spanish Squat Setup",
                    "url": "https://www.youtube.com/watch?v=abc12345678&t=30s",
                }
            ],
            "is_trusted_channel": True,
        }
    )
