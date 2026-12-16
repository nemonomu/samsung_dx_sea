INSERT INTO public.dx_xpath_selectors
    (corp, product_line, account_name, page_type, data_field, xpath, is_active)
SELECT 'SEA', 'TV', 'Amazon', 'detail', v.data_field, v.xpath, TRUE
FROM (VALUES
    ('review_container_fallback3', '//div[@data-hook=''mobley-review-content'']'),
    ('review_content_fallback3', './/div[@data-hook=''reviewRichContentContainer'']//p')
) AS v(data_field, xpath)
WHERE NOT EXISTS (
    SELECT 1 FROM public.dx_xpath_selectors s
    WHERE s.corp = 'SEA' AND s.product_line = 'TV'
      AND s.account_name = 'Amazon' AND s.page_type = 'detail'
      AND s.data_field IN ('review_container_fallback3', 'review_content_fallback3')
)
RETURNING data_field, xpath, is_active;
