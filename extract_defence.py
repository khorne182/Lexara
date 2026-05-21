import pdfplumber
import re

pdf_path = r"c:\Users\Monkey\Desktop\ai agents\lexara\knowledge_base\High Court of Lagos State (Civil Procedure) Rules 2019.pdf"

with pdfplumber.open(pdf_path) as pdf:
    full_text = ""
    for page in pdf.pages:
        text = page.extract_text()
        if text: full_text += text + "\n"

# Search for the exact wording:
# In Lagos Rules 2019, it's Order 17 or Order 19?
matches = re.finditer(r"(.{0,100}\b(42|forty-two) days\b.{0,100})", full_text, re.IGNORECASE)
print("Looking for 42 days:")
for match in matches:
    print(match.group(1))

matches2 = re.finditer(r"(.{0,100}shall within \d+ days.{0,100}defence.{0,100})", full_text, re.IGNORECASE)
print("\nLooking for 'shall within X days... defence':")
for match in matches2:
    print(match.group(1))

