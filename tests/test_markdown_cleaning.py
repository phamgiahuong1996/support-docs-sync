from main import Article, clean_html_to_markdown


def test_clean_html_to_markdown_removes_noise_and_relativizes_support_links():
    article = Article(
        id=1,
        title="Add YouTube",
        url="https://support.optisigns.com/hc/en-us/articles/1",
        slug="1-add-youtube",
        updated_at="2026-01-01T00:00:00Z",
        html="""
        <style>.hidden{}</style>
        <h2 class="title">Steps</h2>
        <p>Open <a href="https://support.optisigns.com/hc/en-us/articles/2">related</a>.</p>
        <pre><code>print("ok")</code></pre>
        <script>alert("x")</script>
        """,
    )

    markdown = clean_html_to_markdown(article)

    assert "# Add YouTube" in markdown
    assert "## Steps" in markdown
    assert "(/hc/en-us/articles/2)" in markdown
    assert "print(\"ok\")" in markdown
    assert "## Source" in markdown
    assert markdown.count("Article URL: https://support.optisigns.com/hc/en-us/articles/1") == 2
    assert markdown.rstrip().endswith("Article URL: https://support.optisigns.com/hc/en-us/articles/1")
    assert "alert" not in markdown

