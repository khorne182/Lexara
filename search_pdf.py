import pdfplumber

pdf_path = r"c:\Users\Monkey\Desktop\ai agents\lexara\knowledge_base\High Court of Lagos State (Civil Procedure) Rules 2019.pdf"

with pdfplumber.open(pdf_path) as pdf:
    for page in pdf.pages:
        text = page.extract_text()
        if text and "defence" in text.lower() and "writ" in text.lower() and ("time" in text.lower() or "days" in text.lower()):
            if "order" in text.lower():
                print(f"--- PAGE {page.page_number} ---")
                print(text[:800])
