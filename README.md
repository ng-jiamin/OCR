# Grocery Receipts

1. Open this folder in VS Code. Install the Live Server extension if needed.
2. In the VS Code PowerShell terminal, start Flask with Python.

       python app.py

   On a new machine, install Python and the packages before starting Flask.

       python -m pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
       python -m pip install -r requirements.txt

3. Keep Flask running. Right-click web/index.html and choose **Open with Live Server**. The default API is at http://127.0.0.1:5000 and Live Server can use localhost or 127.0.0.1 on port 5500. You can also open http://127.0.0.1:5000 to run the page directly from Flask.
4. Select one or more upright, portrait receipt photos. The scan rejects horizontal images, upside-down receipts that it can identify, and images without enough recognisable receipt details. Review each result before saving it. If the paid total is blank, enter the printed amount or use the item sum when it matches the amount paid. The first scan may take longer while EasyOCR downloads its models.

5. To correct a saved receipt, select **Edit** beside it in Receipt history. Change the date, amount paid or item details and select **Save changes**. The spending totals refresh using the updated values.

6. Select **Add manually** to enter a purchase date and one or more items without a photo. Leave the paid total blank to use the sum of the prices, or enter the amount paid. The entry can be edited or deleted from the same history.

## How it works

- web/app.js sends each photo to Flask as multipart form data. app.py validates and normalises the image, then calls EasyOCR in CPU mode.
- receipt_parser.py groups text boxes into printed rows. It reads the trailing price, uses the last of two adjacent prices, and subtracts recognised discounts, including Lidl Plus coupons and multibuy offers, from the preceding item. Basket-level discounts belong in the amount paid.
- SQLite stores the confirmed receipt and item prices in %LOCALAPPDATA%/GroceryReceipts/receipts.sqlite3. The original photos stay on your device and are processed in memory. An identical image file cannot be saved twice.
- Both spending totals sum the confirmed amount paid once per receipt. The date range is inclusive and uses purchase dates. The current month follows the local date of the computer running Flask.
- This is a local, single-user starter for English-language EUR receipts, with day-first dates such as 05/11/2026 or 5 Nov 2026. Store layouts differ, so review cropped, unusual, or unclear receipts against the original and correct any missed or misread rows.
