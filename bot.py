def download_bhutan_pdf():
    update_status(1, "running", f"অফিসিয়াল পেজ ভিজিট করা হচ্ছে: {SOURCE_URL} (স্লট: {SLOT})")
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Referer": "https://www.kanchenjungalottery.com/"
    }
    resp = requests.get(SOURCE_URL, headers=headers, timeout=30)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    slot_keywords = {
        "11:55AM": ["11:55", "11.55", "1155", "morning", "mr"],
        "4PM": ["4:00", "4.00", "04:00", "4pm", "4 pm", "day", "dy"],
        "6PM": ["6:00", "6.00", "06:00", "6pm", "6 pm", "evening", "ev", "8:00", "8pm"]
    }
    keys = slot_keywords.get(SLOT, [SLOT.lower()])

    pdf_candidates = []
    for a in soup.find_all("a"):
        href = (a.get("href") or "").strip()
        onclick = (a.get("onclick") or "").strip()
        link_text = " ".join(a.get_text(" ", strip=True).split()).lower()

        # javascript:void(0) বা ফাঁকা লিংক বাদ দেওয়া
        actual_url = ""
        if href and not href.lower().startswith("javascript:") and href != "#":
            actual_url = href
        elif ".pdf" in onclick.lower():
            m = re.search(r"['\"]([^'\"]+\.pdf[^'\"]*)['\"]", onclick, re.IGNORECASE)
            if m:
                actual_url = m.group(1)

        if not actual_url:
            continue

        parent = a.find_parent(["tr", "div", "li", "section"])
        parent_text = " ".join(parent.get_text(" ", strip=True).split()).lower() if parent else ""

        if ("pdf" in link_text) or (".pdf" in actual_url.lower()):
            full_url = actual_url if actual_url.startswith("http") else requests.compat.urljoin(SOURCE_URL, actual_url)
            pdf_candidates.append({
                "url": full_url,
                "link_text": link_text,
                "context": f"{link_text} {parent_text} {actual_url.lower()}"
            })

    if not pdf_candidates:
        raise RuntimeError(f"আজকের ({TODAY_STR} - {SLOT}) আসল PDF লিংক এখনো ওয়েবসাইটে প্রকাশিত হয়নি। রেজাল্ট বেরোনোর পর আবার চেষ্টা করুন।")

    selected_url = None
    for c in pdf_candidates:
        if "pdf file" in c["link_text"] and any(k in c["context"] for k in keys):
            selected_url = c["url"]
            break
    if not selected_url:
        for c in pdf_candidates:
            if any(k in c["context"] for k in keys):
                selected_url = c["url"]
                break
    if not selected_url:
        slot_index_map = {"11:55AM": 0, "4PM": 1, "6PM": 2}
        idx = slot_index_map.get(SLOT, 0)
        selected_url = pdf_candidates[idx]["url"] if idx < len(pdf_candidates) else pdf_candidates[0]["url"]

    update_status(1, "running", f"PDF File লিংক পাওয়া গেছে, ডাউনলোড হচ্ছে: {selected_url}", pdf_url=selected_url)
    pdf_resp = requests.get(selected_url, headers=headers, timeout=45)
    pdf_resp.raise_for_status()

    if not pdf_resp.content.startswith(b"%PDF"):
        raise RuntimeError(f"সঠিক %PDF ফাইল পাওয়া যায়নি: {selected_url}")

    pdf_path = "work/bhutan_result.pdf"
    with open(pdf_path, "wb") as f:
        f.write(pdf_resp.content)

    update_status(1, "done", "ভুটান লটারির PDF সফলভাবে ডাউনলোড হয়েছে।", pdf_url=selected_url)
    return pdf_path
