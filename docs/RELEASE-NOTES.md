# Closet Lint 0.5.2 · 24 December 2026

Fix opening Closet Lint through a dashboard link on a sibling subdomain. Top-level visits to the app now work for both same-site and cross-site navigation; protections on API requests, photos, origins and write tokens remain in place.

Back up, replace the app while keeping your existing data folder, and verify that your wardrobe opens normally.

# Closet Lint 0.5.1 · 21 December 2026

A startup correction and maintenance updates for the 0.5 release.

- Fix startup when Python uses a legacy text encoding. A valid wardrobe could incorrectly show “The stored wardrobe or backup could not be read.” No data repair or migration is needed.
- Update optional photo processing dependencies and browser, accessibility, and build tooling.

Back up before updating, replace the app while keeping your existing data folder, and verify that your wardrobe and photos open normally.

# Closet Lint 0.5.0 · 8 November 2026

A new view of your wardrobe habits, short quizzes to explore your preferences, and easier ways to plan outfits and compare wishlist finds.

## New: My almanac

See your month in color. My almanac turns the colors from outfits you actually wore into a beautiful visual calendar, revealing the shades you reach for and how they change over time. It grows as you log wears.

Alongside that visualization, find upcoming trips and scheduled outfits, wardrobe highlights, and optional local sky and weather. The new Profile area brings My almanac, Sizes & fit, Comfort zone, and Settings together.

## More new features

- **Comfort zone:** eight fun, short quizzes about what you like to wear. Answers help shape wishlist rankings and Outfit Lab ideas. Skip anything, change answers, and optionally highlight three favorites per quiz.
- **Outfit schedule:** a dedicated page with Agenda and Month views for everyday plans and dated trip outfits.
- **Tidy titles & tags:** ask your AI assistant for suggestions, then review and edit them before saving.
- **Duplicate trips and collections:** reuse a plan or group of pieces as an independent copy.
- **Closet tabs and outfit names:** choose extra category tabs and a naming style for suggested outfits.

## Improvements to everyday use

- **Forms and controls:** clearer field grouping, consistent buttons and switches, visible choices in place of some dropdowns, store autocomplete, and more comfortable mobile layouts.
- **Wishlist:** richer evidence highlights gaps worth filling and connected styles to explore, groups your preferences and cautions, and suggests pieces to try together. Your own ranking order stays under your control.
- **Outfit Lab:** stronger seasonal and occasion guidance, fewer unnecessary layers, and better required coverage choices. Refresh one main piece or flag a pair that does not work for you.
- **Outfit boards:** saved thumbnails show the complete design. Adjust controls and session Undo make editing easier.
- **Imports and photos:** easier return to unfinished work, clearer saved results and photo follow-up, and improved background removal for jewelry and eyewear.

See [Using Closet Lint](USING-CLOSET-LINT.md) for feature guidance.

# Closet Lint 0.4.0

Plan daily outfits for trips, customize your categories, and give pieces their own photos from multipack images.

## Trips and everyday planning

- A redesigned trip planner with outfit suggestions for each day, pinned choices, packing quantities, and checklists.
- Export packing lists for print/PDF or as Markdown text, with optional photos and outfit combinations.
- Clearer calendar day details and thumbnails that favor representative pieces, including days with only accessories.

## A more flexible closet

- Customize categories to suit your wardrobe, with more options, searchable choices, and category selection during setup.
- Pullover, cardigan, and sweater vest types with clearer layering choices.
- Optional Metal & finish tags for jewelry, watches, and bags.
- Record approximate acquisition dates.
- See the last 10 days of wear on each piece page, with Hot and Very hot indicators based on logged wear days in the last 30 days.

## Imports, photos, and assistance

- Dedicated bulk import and Tidy photos pages that let you return to unfinished reviews.
- Use your AI assistant to isolate individual items from multipack photos on a plain white background, then review before saving. Originals and wear history stay available.
- Ask the Oracle with selected wardrobe details and optional photos through your own AI assistant.
- Remembered workflow choices and clearer local, hosted SSH, and download/upload instructions. Direct access still needs a connection configured in the AI assistant session.

## Reliability and usability

Older tabs are prevented from silently overwriting newer saved data. Outfit wear logging saves completely or leaves the wardrobe unchanged. Board photo refresh and removal are more reliable, save feedback is steadier, and controls and menus fit more consistently on smaller screens. Keyboard board controls, focus visibility, screen reader labels, and text contrast have improved.

Local installation still needs Python and a browser. Optional photo tools need separate setup. Private hosting remains experimental, with separate access protection and backups. See [installation](GETTING-STARTED.md#start-the-app), [hosting](WEB-HOSTING.md), and [updating](GETTING-STARTED.md#updating-and-moving).

See [testing](../CONTRIBUTING.md#testing) and the [accessibility review](../CONTRIBUTING.md#accessibility) for verification limits. Full accessibility conformance and Windows/macOS installation have not been established.
