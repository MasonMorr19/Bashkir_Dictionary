"""
Audio Service: Text-to-Speech for Bashkir
==========================================
Provides audio generation for Bashkir vocabulary and sentences.
Uses gTTS with Russian voice as approximation (until native Bashkir TTS available).
Includes retry logic with exponential backoff and pre-caching functionality.
"""

import hashlib
import os
import sys
import json
import time
import random
from pathlib import Path
from typing import Optional, Dict, List, Callable
import logging

# Add parent directory to path to import shared utilities
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

try:
    from utils.retry import RetryConfig
except ImportError:
    # Fallback if utils not available
    from dataclasses import dataclass, field
    from typing import Tuple, Type

    @dataclass
    class RetryConfig:
        """Configuration for retry behavior."""
        max_retries: int = 4
        base_delay: float = 2.0
        max_delay: float = 60.0
        exponential_base: float = 2.0
        retryable_exceptions: Tuple[Type[Exception], ...] = field(
            default_factory=lambda: (ConnectionError, TimeoutError, OSError)
        )

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Try to import gTTS
try:
    from gtts import gTTS
    from gtts.tts import gTTSError
    GTTS_AVAILABLE = True
except ImportError:
    GTTS_AVAILABLE = False
    gTTSError = Exception
    logger.warning("gTTS not available. Audio generation will be disabled.")


class AudioService:
    """Service for generating and managing audio files with retry logic."""

    # Default retry configuration
    DEFAULT_MAX_RETRIES = 4
    DEFAULT_BASE_DELAY = 2.0
    DEFAULT_MAX_DELAY = 60.0

    def __init__(self, cache_dir: str = "audio_cache",
                 max_retries: int = None,
                 base_delay: float = None,
                 max_delay: float = None):
        """
        Initialize the audio service.

        Args:
            cache_dir: Directory to store generated audio files
            max_retries: Maximum retry attempts for failed requests
            base_delay: Initial delay for exponential backoff (seconds)
            max_delay: Maximum delay between retries (seconds)
        """
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

        # Retry configuration
        self.max_retries = max_retries if max_retries is not None else self.DEFAULT_MAX_RETRIES
        self.base_delay = base_delay if base_delay is not None else self.DEFAULT_BASE_DELAY
        self.max_delay = max_delay if max_delay is not None else self.DEFAULT_MAX_DELAY

        # Subdirectories for different audio types
        (self.cache_dir / "words").mkdir(exist_ok=True)
        (self.cache_dir / "sentences").mkdir(exist_ok=True)
        (self.cache_dir / "phrases").mkdir(exist_ok=True)

        # Rate limiting: track last request time
        self._last_request_time = 0
        self._min_request_interval = 0.5  # Minimum 500ms between requests

    def _get_cache_key(self, text: str) -> str:
        """Generate a cache key for the text."""
        return hashlib.md5(text.encode('utf-8')).hexdigest()

    def _get_cache_path(self, text: str, audio_type: str = "words") -> Path:
        """Get the cache file path for a text."""
        key = self._get_cache_key(text)
        return self.cache_dir / audio_type / f"{key}.mp3"

    def _rate_limit(self):
        """Apply rate limiting to avoid 429 errors."""
        elapsed = time.time() - self._last_request_time
        if elapsed < self._min_request_interval:
            time.sleep(self._min_request_interval - elapsed)
        self._last_request_time = time.time()

    def generate_audio(self, text: str, audio_type: str = "words",
                       slow: bool = False, force: bool = False) -> Optional[str]:
        """
        Generate audio for text with retry logic and caching.

        Args:
            text: The text to convert to speech
            audio_type: Type of audio (words, sentences, phrases)
            slow: Whether to generate slow speech
            force: Force regeneration even if cached

        Returns:
            Path to the audio file, or None if generation failed
        """
        if not GTTS_AVAILABLE:
            logger.warning("gTTS not available")
            return None

        cache_path = self._get_cache_path(text, audio_type)

        # Return cached version if available
        if cache_path.exists() and not force:
            return str(cache_path)

        # Use retry logic for network call
        return self._generate_with_retry(text, cache_path, slow)

    def _generate_with_retry(self, text: str, cache_path: Path, slow: bool) -> Optional[str]:
        """
        Internal method to generate audio with retry logic.

        Uses exponential backoff with jitter for 429 and other errors.
        """
        last_exception = None

        for attempt in range(self.max_retries + 1):
            try:
                self._rate_limit()

                # Use Russian as approximation for Bashkir
                tts = gTTS(text=text, lang='ru', slow=slow)
                tts.save(str(cache_path))
                logger.info(f"Generated audio for: {text[:30]}...")
                return str(cache_path)

            except gTTSError as e:
                last_exception = e
                error_msg = str(e).lower()

                # Check if it's a rate limit error (429)
                if '429' in str(e) or 'too many requests' in error_msg:
                    if attempt < self.max_retries:
                        delay = min(self.base_delay * (2 ** attempt) + random.uniform(0, 1), self.max_delay)
                        logger.warning(
                            f"Rate limited (429) on attempt {attempt + 1}/{self.max_retries + 1}. "
                            f"Waiting {delay:.1f}s before retry..."
                        )
                        time.sleep(delay)
                        continue

                # For other errors, also retry with backoff
                if attempt < self.max_retries:
                    delay = min(self.base_delay * (2 ** attempt), self.max_delay)
                    logger.warning(
                        f"gTTS error on attempt {attempt + 1}/{self.max_retries + 1}: {e}. "
                        f"Retrying in {delay:.1f}s..."
                    )
                    time.sleep(delay)
                else:
                    logger.error(f"Failed to generate audio after {self.max_retries + 1} attempts: {e}")

            except Exception as e:
                logger.error(f"Unexpected error generating audio: {e}")
                return None

        return None

    def generate_word_audio(self, word: str, slow: bool = True) -> Optional[str]:
        """Generate audio for a single word (slower for learning)."""
        return self.generate_audio(word, audio_type="words", slow=slow)

    def generate_sentence_audio(self, sentence: str, slow: bool = False) -> Optional[str]:
        """Generate audio for a sentence."""
        return self.generate_audio(sentence, audio_type="sentences", slow=slow)

    def generate_phrase_audio(self, phrase: str) -> Optional[str]:
        """Generate audio for a phrase."""
        return self.generate_audio(phrase, audio_type="phrases", slow=False)

    def batch_generate(self, texts: list, audio_type: str = "words",
                       delay_between: float = 0.5) -> Dict[str, Optional[str]]:
        """
        Generate audio for multiple texts with rate limiting.

        Args:
            texts: List of texts to convert
            audio_type: Type of audio
            delay_between: Delay between requests in seconds

        Returns:
            Dict mapping text to audio file path
        """
        results = {}
        total = len(texts)

        for i, text in enumerate(texts):
            logger.info(f"Generating audio {i + 1}/{total}: {text[:30]}...")
            results[text] = self.generate_audio(text, audio_type)

            # Add delay between requests to avoid rate limiting
            if i < total - 1:
                time.sleep(delay_between)

        return results

    def precache_vocabulary(
        self,
        words: List[Dict] = None,
        words_json_path: str = None,
        audio_type: str = "words",
        slow: bool = True,
        progress_callback: Optional[Callable[[int, int], None]] = None,
        priority_limit: Optional[int] = None,
        delay_between: float = 0.5,
        skip_existing: bool = True,
    ) -> Dict[str, any]:
        """
        Pre-cache audio for vocabulary words.

        Can accept either a list of word dictionaries or a path to words.json.

        Args:
            words: List of word dictionaries with 'bashkir' key
            words_json_path: Path to words.json file (alternative to words)
            audio_type: Type of audio to generate
            slow: Whether to use slow speech
            progress_callback: Optional callback(completed, total) for progress
            priority_limit: Optional limit to cache only top N words by frequency
            delay_between: Delay between requests in seconds
            skip_existing: Skip words that already have cached audio

        Returns:
            Statistics about the caching operation
        """
        stats = {
            'total_words': 0,
            'skipped': 0,
            'generated': 0,
            'failed': 0,
            'failed_words': []
        }

        # Load words from JSON if path provided
        if words_json_path and not words:
            try:
                with open(words_json_path, 'r', encoding='utf-8') as f:
                    words = json.load(f)
            except Exception as e:
                logger.error(f"Failed to load words.json: {e}")
                return stats

        if not words:
            logger.error("No words provided for pre-caching")
            return stats

        # Sort by frequency rank if available
        sorted_words = sorted(words, key=lambda w: w.get('frequency_rank', 999))

        if priority_limit:
            sorted_words = sorted_words[:priority_limit]

        stats['total_words'] = len(sorted_words)

        logger.info(f"Starting precache of {len(sorted_words)} vocabulary items...")

        for i, word_data in enumerate(sorted_words):
            text = word_data.get('bashkir', '')
            if not text:
                continue

            cache_path = self._get_cache_path(text, audio_type)

            # Skip if already cached
            if skip_existing and cache_path.exists():
                stats['skipped'] += 1
                if progress_callback:
                    progress_callback(i + 1, len(sorted_words))
                continue

            logger.info(f"Pre-caching ({i + 1}/{len(sorted_words)}): {text}")

            result = self.generate_audio(text, audio_type, slow=slow)

            if result:
                stats['generated'] += 1
            else:
                stats['failed'] += 1
                stats['failed_words'].append(text)

            if progress_callback:
                progress_callback(i + 1, len(sorted_words))

            # Rate limiting
            if i < len(sorted_words) - 1:
                time.sleep(delay_between)

        logger.info(
            f"Pre-caching complete: {stats['generated']} generated, "
            f"{stats['skipped']} skipped, {stats['failed']} failed"
        )

        return stats

    def get_uncached_words(self, words: List, audio_type: str = "words") -> List:
        """
        Get list of words that don't have cached audio.

        Args:
            words: List of word strings or word dictionaries with 'bashkir' key
            audio_type: Type of audio to check

        Returns:
            List of words that need audio generation
        """
        uncached = []
        for word in words:
            if isinstance(word, dict):
                text = word.get('bashkir', '')
            else:
                text = word

            if text:
                cache_path = self._get_cache_path(text, audio_type)
                if not cache_path.exists():
                    uncached.append(word)
        return uncached

    def get_audio_path(self, text: str, audio_type: str = "words") -> Optional[str]:
        """Get the audio file path if it exists."""
        cache_path = self._get_cache_path(text, audio_type)
        if cache_path.exists():
            return str(cache_path)
        return None

    def is_cached(self, text: str, audio_type: str = "words") -> bool:
        """Check if audio for text is already cached."""
        cache_path = self._get_cache_path(text, audio_type)
        return cache_path.exists()

    def clear_cache(self, audio_type: Optional[str] = None):
        """
        Clear cached audio files.

        Args:
            audio_type: Specific type to clear, or None for all
        """
        if audio_type:
            cache_subdir = self.cache_dir / audio_type
            if cache_subdir.exists():
                for file in cache_subdir.glob("*.mp3"):
                    file.unlink()
                logger.info(f"Cleared {audio_type} cache")
        else:
            for subdir in ["words", "sentences", "phrases"]:
                self.clear_cache(subdir)
            logger.info("Cleared all audio cache")

    def get_cache_stats(self) -> Dict:
        """Get statistics about the audio cache."""
        stats = {
            'total_files': 0,
            'total_size_mb': 0,
            'by_type': {}
        }

        for audio_type in ["words", "sentences", "phrases"]:
            type_dir = self.cache_dir / audio_type
            if type_dir.exists():
                files = list(type_dir.glob("*.mp3"))
                size = sum(f.stat().st_size for f in files)
                stats['by_type'][audio_type] = {
                    'files': len(files),
                    'size_mb': round(size / (1024 * 1024), 2)
                }
                stats['total_files'] += len(files)
                stats['total_size_mb'] += size

        stats['total_size_mb'] = round(stats['total_size_mb'] / (1024 * 1024), 2)
        return stats


class AudioPlayer:
    """Simple audio player interface for Streamlit."""

    def __init__(self, audio_service: AudioService):
        """Initialize with an audio service."""
        self.audio_service = audio_service

    def get_audio_html(self, text: str, audio_type: str = "words") -> Optional[str]:
        """
        Get HTML audio element for text.

        Returns HTML string that can be rendered with st.markdown(unsafe_allow_html=True)
        """
        audio_path = self.audio_service.get_audio_path(text, audio_type)

        if not audio_path:
            # Try to generate
            audio_path = self.audio_service.generate_audio(text, audio_type)

        if audio_path and Path(audio_path).exists():
            # Read file and encode as base64 for inline audio
            import base64
            with open(audio_path, 'rb') as f:
                audio_bytes = f.read()
            audio_b64 = base64.b64encode(audio_bytes).decode()

            return f'''
            <audio controls style="height: 30px;">
                <source src="data:audio/mp3;base64,{audio_b64}" type="audio/mp3">
                Your browser does not support the audio element.
            </audio>
            '''

        return None

    def get_audio_bytes(self, text: str, audio_type: str = "words") -> Optional[bytes]:
        """Get audio as bytes for Streamlit st.audio()."""
        audio_path = self.audio_service.get_audio_path(text, audio_type)

        if not audio_path:
            audio_path = self.audio_service.generate_audio(text, audio_type)

        if audio_path and Path(audio_path).exists():
            with open(audio_path, 'rb') as f:
                return f.read()

        return None


# Singleton instance
_audio_service = None

def get_audio_service(cache_dir: str = "audio_cache") -> AudioService:
    """Get or create the singleton audio service."""
    global _audio_service
    if _audio_service is None:
        _audio_service = AudioService(cache_dir)
    return _audio_service


def precache_all_vocabulary(words_json_path: str = None, cache_dir: str = "audio_cache"):
    """
    Convenience function to pre-cache all vocabulary audio.

    Args:
        words_json_path: Path to words.json (defaults to standard location)
        cache_dir: Directory for audio cache
    """
    if words_json_path is None:
        # Default path relative to this module
        module_dir = Path(__file__).parent.parent
        words_json_path = module_dir / "data" / "words.json"

    service = AudioService(cache_dir)
    stats = service.precache_vocabulary(words_json_path=str(words_json_path))

    return stats


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Bashkir Audio Service")
    parser.add_argument("--precache", action="store_true", help="Pre-cache all vocabulary audio")
    parser.add_argument("--words-json", type=str, help="Path to words.json file")
    parser.add_argument("--cache-dir", type=str, default="audio_cache", help="Audio cache directory")
    parser.add_argument("--delay", type=float, default=0.5, help="Delay between requests (seconds)")
    parser.add_argument("--stats", action="store_true", help="Show cache statistics")
    parser.add_argument("--test", action="store_true", help="Test audio generation")

    args = parser.parse_args()

    if not GTTS_AVAILABLE:
        print("gTTS not available. Install with: pip install gTTS")
        exit(1)

    service = AudioService(args.cache_dir)

    if args.stats:
        print("\nCache Statistics:")
        stats = service.get_cache_stats()
        print(f"  Total files: {stats['total_files']}")
        print(f"  Total size: {stats['total_size_mb']} MB")
        for audio_type, type_stats in stats['by_type'].items():
            print(f"  {audio_type}: {type_stats['files']} files, {type_stats['size_mb']} MB")

    elif args.precache:
        print("\nPre-caching vocabulary audio...")
        words_path = args.words_json
        if not words_path:
            # Try default path
            module_dir = Path(__file__).parent.parent
            words_path = module_dir / "data" / "words.json"

        if not Path(words_path).exists():
            print(f"Error: words.json not found at {words_path}")
            exit(1)

        stats = service.precache_vocabulary(words_json_path=str(words_path), delay_between=args.delay)
        print(f"\nResults:")
        print(f"  Total words: {stats['total_words']}")
        print(f"  Generated: {stats['generated']}")
        print(f"  Skipped (already cached): {stats['skipped']}")
        print(f"  Failed: {stats['failed']}")

        if stats['failed_words']:
            print(f"\nFailed words: {', '.join(stats['failed_words'][:10])}")
            if len(stats['failed_words']) > 10:
                print(f"  ... and {len(stats['failed_words']) - 10} more")

    elif args.test:
        print("\nTesting audio generation with retry logic...")

        # Test word generation
        print("Testing word audio generation...")
        result = service.generate_word_audio("бал")
        print(f"Generated: {result}")

        # Test sentence generation
        print("\nTesting sentence audio generation...")
        result = service.generate_sentence_audio("Мин Башҡортостан яратам")
        print(f"Generated: {result}")

        # Get stats
        print("\nCache stats:")
        print(service.get_cache_stats())

    else:
        parser.print_help()
