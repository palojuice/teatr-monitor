"""Monitor dostępności biletów w Teatrze im. J. Słowackiego w Krakowie."""
import warnings

# Systemowy Python na macOS jest zbudowany z LibreSSL – urllib3 v2 ostrzega o tym
# przy każdym starcie, choć połączenia HTTPS działają poprawnie.
warnings.filterwarnings("ignore", message="urllib3 v2 only supports OpenSSL")

__version__ = "1.0.0"
