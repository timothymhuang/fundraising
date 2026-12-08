"""
Website Dollar Value Monitor
----------------------------
Uses Selenium to navigate to a website, click a button, and read a dollar value.
Compares the value against the last recorded value stored in a local text file.
If the value has increased, sends an alert via a Discord webhook, updates the
stored value, and cleanly exits.

Prerequisites:
    pip install selenium requests
"""

from decimal import Decimal, InvalidOperation
import logging
import os
import re
import sys
from typing import Optional

import requests
from selenium import webdriver
from selenium.common.exceptions import TimeoutException, WebDriverException
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

# =============================================================================
# CONFIGURATION - Update these values for your target website and Discord server
# =============================================================================

TARGET_URL = "https://fundraise.givesmart.com/vf/cbuisp/team/southeastasiaenc7"

# Locator strategy and selector for the "Fundraisers" tab button to click
BUTTON_BY = By.CSS_SELECTOR
BUTTON_SELECTOR = "a#tab-1"

# Unique URL of your specific fundraiser card
FUNDRAISER_HREF = "https://fundraise.givesmart.com/vf/cbuisp/TimothyHuang"

# Locator strategy and selector for the raised dollar value inside your card only
# (.stat:first-child targets the raised amount, skipping the second .stat which is "Goal")
VALUE_BY = By.CSS_SELECTOR
VALUE_SELECTOR = f'a.content[href="{FUNDRAISER_HREF}"] .stats .stat:first-child .stat-value'

# Path to the text file storing the last recorded dollar value
STATE_FILE = "last_value.txt"

# Your Discord Webhook URL (Server Settings -> Integrations -> Webhooks)
DISCORD_WEBHOOK_URL = "https://discord.com/api/webhooks/1579787982620200960/Ma91jNLQ8dANCFBLr03DVY61cKHHSEz047tAzEo0Kb8Sfx9VzKn6ATJOPWWH30aD6SsC"

# Browser settings
HEADLESS_MODE = False      # Set to True to run silently in the background
WAIT_TIMEOUT_SECONDS = 15  # Max seconds to wait for elements to appear

# =============================================================================
# LOGGING SETUP
# =============================================================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)


# =============================================================================
# HELPER FUNCTIONS
# =============================================================================

def parse_dollar_value(raw_text: str) -> Decimal:
    """
    Extracts and converts a dollar string (e.g., '$1,234.56' or '1234.56 USD')
    into a Decimal object for accurate financial comparison.
    """
    # Match an optional minus sign, digits with optional commas, and optional decimals
    match = re.search(r"-?\d{1,3}(?:,\d{3})*(?:\.\d+)?|-?\d+(?:\.\d+)?", raw_text)
    if not match:
        raise ValueError(f"Could not find a valid numeric dollar value in text: {raw_text!r}")

    cleaned_number = match.group(0).replace(",", "")
    try:
        return Decimal(cleaned_number)
    except InvalidOperation as exc:
        raise ValueError(f"Failed to convert {cleaned_number!r} to Decimal.") from exc


def read_last_value(filepath: str) -> Optional[Decimal]:
    """
    Reads the previously recorded dollar value from the state text file.
    Returns None if the file does not exist or is empty.
    """
    if not os.path.exists(filepath):
        logger.info("State file '%s' not found. Treating this run as the initial baseline.", filepath)
        return None

    try:
        with open(filepath, "r", encoding="utf-8") as file:
            content = file.read().strip()
            if not content:
                logger.warning("State file '%s' is empty. Treating as initial baseline.", filepath)
                return None
            return parse_dollar_value(content)
    except (OSError, ValueError) as exc:
        logger.error("Error reading state file '%s': %s", filepath, exc)
        return None


def save_current_value(filepath: str, value: Decimal) -> None:
    """
    Writes the latest dollar value to the state text file.
    """
    try:
        with open(filepath, "w", encoding="utf-8") as file:
            file.write(f"{value:.2f}\n")
        logger.info("Saved new value ($%.2f) to '%s'.", value, filepath)
    except OSError as exc:
        logger.error("Failed to save value to '%s': %s", filepath, exc)


def send_discord_webhook(
    webhook_url: str,
    old_value: Decimal,
    new_value: Decimal,
    source_url: str,
) -> None:
    """
    Sends a formatted notification to Discord via webhook using the requests library.
    """
    if "YOUR_WEBHOOK_ID" in webhook_url:
        logger.warning("Discord webhook URL is still set to the placeholder. Skipping notification.")
        return

    difference = new_value - old_value
    payload = {
        "username": "Price Monitor Bot",
        "embeds": [
            {
                "title": "New Donation!",
                "url": source_url,
                "color": 3066993,  # Discord Green
                "fields": [
                    {"name": "Previous Value", "value": f"${old_value:,.2f}", "inline": True},
                    {"name": "New Value", "value": f"${new_value:,.2f}", "inline": True},
                    {"name": "Increase", "value": f"+${difference:,.2f}", "inline": True},
                ],
            }
        ],
    }

    try:
        response = requests.post(webhook_url, json=payload, timeout=10)
        response.raise_for_status()
        logger.info("Discord webhook notification sent successfully.")
    except requests.RequestException as exc:
        logger.error("Failed to send Discord webhook notification: %s", exc)


def send_discord_timeout_alert(
    webhook_url: str,
    source_url: str,
    error_details: str,
) -> None:
    """
    Sends an alert to Discord via webhook when the script times out waiting
    for an element on the webpage.
    """
    if "YOUR_WEBHOOK_ID" in webhook_url:
        logger.warning("Discord webhook URL is still set to the placeholder. Skipping timeout alert.")
        return

    # Keep error details concise to stay within Discord's embed field limits
    cleaned_error = (error_details.strip() or "Timed out waiting for webpage element.")[:1000]

    payload = {
        "username": "Price Monitor Bot",
        "embeds": [
            {
                "title": "Monitor Script Timed Out",
                "url": source_url,
                "color": 15158332,  # Discord Red
                "description": (
                    f"The script timed out after {WAIT_TIMEOUT_SECONDS} seconds "
                    "while waiting for an element to load."
                ),
                "fields": [
                    {"name": "Error Details", "value": f"```{cleaned_error}```", "inline": False},
                ],
            }
        ],
    }

    try:
        response = requests.post(webhook_url, json=payload, timeout=10)
        response.raise_for_status()
        logger.info("Discord timeout alert sent successfully.")
    except requests.RequestException as exc:
        logger.error("Failed to send Discord timeout alert: %s", exc)


def fetch_dollar_value_from_website() -> Decimal:
    """
    Launches a Chrome WebDriver instance, navigates to the target URL,
    clicks the configured button, reads the dollar value, and closes the browser.
    """
    chrome_options = Options()
    if HEADLESS_MODE:
        chrome_options.add_argument("--headless=new")
    chrome_options.add_argument("--no-sandbox")
    chrome_options.add_argument("--disable-dev-shm-usage")
    chrome_options.add_argument("--window-size=1920,1080")

    driver = None
    try:
        logger.info("Starting Chrome WebDriver...")
        # Selenium 4+ automatically manages the appropriate ChromeDriver binary
        driver = webdriver.Chrome(options=chrome_options)
        wait = WebDriverWait(driver, WAIT_TIMEOUT_SECONDS)

        logger.info("Navigating to %s", TARGET_URL)
        driver.get(TARGET_URL)

        # Wait until the button is clickable, then click it
        logger.info("Waiting for button (%s: %s)...", BUTTON_BY, BUTTON_SELECTOR)
        button = wait.until(EC.element_to_be_clickable((BUTTON_BY, BUTTON_SELECTOR)))
        button.click()
        logger.info("Button clicked successfully.")

        # Wait until a visible dollar value element containing '$' appears
        # (handles Vue tabs where hidden panels or other stats may share the same class)
        logger.info("Waiting for dollar value element (%s: %s)...", VALUE_BY, VALUE_SELECTOR)

        def find_visible_dollar_element(drv):
            elements = drv.find_elements(VALUE_BY, VALUE_SELECTOR)
            for el in elements:
                if el.is_displayed() and "$" in el.text:
                    return el
            return False

        value_element = wait.until(find_visible_dollar_element)
        raw_value_text = value_element.text.strip()
        logger.info("Raw text read from website: %r", raw_value_text)

        return parse_dollar_value(raw_value_text)

    except TimeoutException as exc:
        logger.error("Timed out waiting for a webpage element: %s", exc)
        raise
    except WebDriverException as exc:
        logger.error("Selenium WebDriver error occurred: %s", exc)
        raise
    finally:
        # Always ensure the browser process is terminated
        if driver is not None:
            logger.info("Closing Chrome WebDriver...")
            driver.quit()


# =============================================================================
# MAIN EXECUTION
# =============================================================================

def main() -> int:
    """
    Main workflow: fetch current value, compare with stored value,
    notify Discord on increase, update state file, and exit.
    """
    try:
        current_value = fetch_dollar_value_from_website()
        logger.info("Parsed current dollar value: $%.2f", current_value)

        last_value = read_last_value(STATE_FILE)

        if last_value is None:
            logger.info("Recording initial value ($%.2f). No alert triggered.", current_value)
        elif current_value > last_value:
            logger.info(
                "Value increased from $%.2f to $%.2f! Triggering Discord webhook...",
                last_value,
                current_value,
            )
            send_discord_webhook(DISCORD_WEBHOOK_URL, last_value, current_value, TARGET_URL)
        elif current_value < last_value:
            logger.info(
                "Value decreased from $%.2f to $%.2f. No alert triggered.",
                last_value,
                current_value,
            )
        else:
            logger.info("Value remained unchanged at $%.2f. No alert triggered.", current_value)

        # Update the text file with the latest value for the next run
        save_current_value(STATE_FILE, current_value)
        return 0

    except TimeoutException as exc:
        logger.error("Script timed out. Sending Discord timeout alert...")
        send_discord_timeout_alert(DISCORD_WEBHOOK_URL, TARGET_URL, str(exc))
        return 1
    except Exception as exc:
        logger.error("Script terminated due to an error: %s", exc)
        return 1


if __name__ == "__main__":
    exit_code = main()
    logger.info("Script finished. Exiting with code %d.", exit_code)
    sys.exit(exit_code)