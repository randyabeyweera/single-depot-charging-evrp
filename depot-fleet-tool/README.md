# Depot fleet tool

This tool compares the daily cost and emissions of a conventional delivery fleet with those of four electric options for a single depot. The user enters one day of orders, prices and vehicle data in an Excel workbook. The tool plans the routes, trips and charging of each fleet, and presents the results in a report with tables and graphs.

| Option | Vehicles | Charging |
|---|---|---|
| S1 Conventional | Diesel or petrol | None |
| S2 Overnight charging | Electric | At the depot during the night, with slow (AC) chargers |
| S3 Daytime charging | Electric | During the night and between trips, with slow (AC) chargers |
| S4 Fast charging | Electric | During the night and between trips, with fast (DC) chargers |
| S5 Larger battery | Electric with a larger battery | At the depot during the night, with slow (AC) chargers |

The report is intended for researchers, reviewers and decision makers in retail and last-mile delivery. An example is given in [example_report.pdf](example_report.pdf).

The model is described in the following paper, in which options S2, S3 and S4 are named Overnight AC, Daytime AC and Daytime DC. Please cite the paper if you use the tool.

> Abeyweera, R. and Perera, L. Depot charging of electric last-mile delivery fleets: Cost and emissions in Colombo, Sri Lanka. Manuscript submitted for publication.

## 1. Install

The tool requires one free program, [uv](https://docs.astral.sh/uv/), which installs Python and all required packages without changing other programs on your computer.

1. Download the ZIP file of this page (green button **Code**, then **Download ZIP**) and unzip it.
2. Open a terminal in the unzipped folder.
   - On a **Mac**, open the app Terminal, type `cd` and a space, drag the folder into the window and press Enter.
   - On **Windows**, right-click in the folder and choose **Open in Terminal**. On Windows 10, hold Shift, right-click and choose PowerShell.
   - On **Linux**, right-click in the folder and choose **Open in Terminal**.
3. Install uv with one line, then close the terminal and open it again in the folder.

Command for Mac and Linux

```
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Command for Windows

```
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

## 2. Try the example

```
uv run depot_fleet_tool.py example_inputs.xlsx
```

The first start takes a few minutes longer, because the packages are downloaded and the solver is prepared. Type `y` to confirm the inputs and `1` for the quick look. The report opens at the end. All customers, orders and prices in the example are invented.

## 3. Prepare your data

The tool compares the fleets for **one day** of orders. Choose the busiest day if you want to know how many vehicles you need. You can calculate a normal day as a second run.

**Clean the orders first.** The quality of the results depends on these data.

1. Export the orders of the day and keep three columns with the order number, the location number and the weight in kg.
2. Remove orders that were cancelled, returned or collected at the store.
3. Give every delivery address one location number, and use the same number for all orders to this address. The depot is always called `DEPOT`.
4. Delete names, street addresses and phone numbers. The tool does not need them.
5. Fill in missing weights, for example from the product list. Do not enter 0 for a weight you do not know.

**Choose one currency.** Pick it in the first row of the sheet *General* and enter all prices in it. Every unit in the workbook then shows this currency, for example *LKR per kWh*, and the report uses it too. If you also enter the exchange rate to USD, the workbook shows every price in USD beside a usual range. A cell turns orange if a price is far away from it, for example because it was typed in cents. The exchange rate is not used in the calculation. A price that you only know in USD can be typed as a formula, for example `=115*General!$C$6`.

**Collect the prices and vehicle data.**

| Value | Where to find it |
|---|---|
| Vehicle price, payload, battery capacity | Quotation and data sheet of the dealer |
| Range of the electric vehicle | Daily use of similar vehicles. The range on a data sheet is often higher |
| Fuel economy, maintenance | Fuel and workshop bills of your fleet |
| Electricity prices, demand charge | Tariff of your electricity supplier for the depot |
| Grid emission factor | National energy authority |
| Driver cost | Payroll, with the contributions of the employer |
| Interest rate | Rate of a bank loan for vehicles |
| Service time per stop | Average of at least 20 stops that you measured |

## 4. Distances between the locations

The tool needs the road distance and the driving time between all locations. There are three ways to provide them. If none is ready, the program asks which one you want.

| Way | What you do | Cost | Saved |
|---|---|---|---|
| **openrouteservice** (recommended) | Enter the coordinates in the sheet *Locations*. The program gets the distances | Free key from [account.heigit.org](https://account.heigit.org). Companies may use it too | Yes |
| **Google Maps** | Enter the coordinates in the sheet *Locations*. The program gets the distances | Your own Google Maps Platform key. The program shows the expected price first | No, the terms of Google do not allow it |
| **Your own distances** | Fill in the sheets *Distances* and *Travel times*, or give a file `distances.csv` | None | Yes |

Only the coordinates are sent to the service, and only after you agree. The key is not shown and not saved. openrouteservice does not allow personal data. If your locations are private homes, check first whether you may send them, or use your own distances.

Your own file `distances.csv` has one line for each direction, with the distance in km and the driving time in minutes.

```
from,to,km,min
DEPOT,C001,3.2,9
C001,DEPOT,3.4,10
C001,C002,2.6,7
```

The times of openrouteservice do not include traffic. If your vehicles usually need 30% longer, enter 1.3 as the traffic factor in the sheet *General*. If you use your own distances, check that the terms of their source allow you to save them.

## 5. Run the tool

```
uv run depot_fleet_tool.py
```

1. The first start creates `depot_inputs.xlsx` and opens it.
2. Choose the currency, then fill in the red cells, each value in the unit beside it. A cell turns yellow when it is filled in. Blue cells already hold a suggested value that you can change. The first page explains each step and counts what is missing.
3. Save and close the workbook, then press Enter in the terminal.
4. If something is missing or looks wrong, the program lists it with the sheet, the cell and what to do. Correct it, save, close and press Enter again.
5. The program shows the totals, the average speed, the energy use, all suggested values and everything that looks unusual. Read this list. A price in cents or a weight in grams is easy to see here. Type `y` if it is right.
6. Choose the level. The program shows the expected time and starts.

You can stop at any time with Control and C. Finished runs are kept, and the same command continues where it stopped. With distances from Google Maps, no runs are kept, because these distances must not be stored.

| Level | Calculates | Useful for |
|---|---|---|
| 1 Quick look | The options for the day with short runs | Checking your inputs |
| 2 Decision | Longer runs, other battery sizes, and what happens if service time, energy use or prices change | A decision for your depot |
| 3 Full study | Level 2, and a map of other order volumes and distances | Research |

On a small computer with 2 processor cores, the example with 25 locations took about half a minute at level 1, 12 minutes at level 2 and one hour at level 3. The first start adds a few minutes of preparation. For 171 locations, level 1 takes an estimated 40 minutes on the same computer, and level 3 takes many hours. More processor cores shorten these times. The program measures the speed of your computer and shows the expected time before it starts.

To use another workbook, for example for a second day, write its name behind the command as in the example.

## 6. If something is missing

Missing values are never replaced without a message.

| What you see | What to do |
|---|---|
| *The inputs are not complete yet* | Correct the cells in the list. The same list is in `input_problems.txt` |
| *The workbook seems to be open in another program* | Save and close it in Excel, then press Enter |
| *S4 Fast charging, because no DC charger is entered* | Fill in the power, price and life of a fast charger if you want to compare this option |
| *The weight is empty* | Enter the weight, or delete the row if the order was cancelled |
| *A round trip of the conventional vehicle takes 9.7 h with loading* | This location cannot be served within the opening hours. Check the distances, the travel times and the hours |
| *openrouteservice did not accept the key* | Copy the key again. A new key can need a few minutes until it works |
| *The program stopped because of an unexpected problem* | Please open an issue on this page and add the file `error_details.txt`. Look through the file first, because it can hold names of your folders |

## 7. The results

Every run gets its own folder in `results`.

| File | Content |
|---|---|
| `report.pdf` | The report. Every section states the main result, shows it in a graph or table and explains how to interpret it |
| `results.xlsx` | All results, with routes, charging and quality checks |
| `figures` | Every graph as PDF and PNG |
| `data` | Every table and every run as CSV |
| `inputs_used.xlsx` | A copy of your workbook, with `orders.csv` and `distances.csv` beside it if you used them |
| `log.txt` | Messages of the program and the reasons for the main result of each section |

**Reliability of the results.** For each option, the tool also calculates a lower bound, which is a cost that no feasible plan can fall below. If the bounds prove that one fleet has the lower cost, the report states this. Otherwise, the result is reported as *not proven*. Differences of up to 1% are reported as a *similar total cost*.

## 8. Limitations

- **Delivery time windows** are not modelled. Fixed delivery hours may require more vehicles than the report shows.
- **Variation between days** is not included. The results apply to the day that was entered.
- **Charging outside the depot** is not considered.
- **Volume of the goods** is not considered. The payload in kg is the only capacity limit.
- **Traffic during the day** is not modelled. Each journey has one travel time.

## 9. Notes for researchers

- The cost function, constraints, lower bound and break-even factor follow Equations (1) to (15) of the paper. The solution method is a hybrid genetic search, written in Python and compiled with Numba.
- Every plan is verified by separate code before it is used.
- Random seeds are fixed, and each run stops after a set number of iterations without improvement. The plans therefore do not depend on the speed of the computer. The lower bounds have a time limit of 15 minutes each, so a difference that is proven on a fast computer may remain unproven on a slow one.
- `--level 2 --yes` starts the tool without questions, and `--workers` sets the number of processor cores. `uv run depot_fleet_tool.py --help` explains them.
- The tests can be run with the following command. The repository also runs them on Mac, Windows and Linux after every change.

```
uv run --no-project --python 3.12 --with-requirements tests/requirements.txt pytest tests -q
```

## Authors, licence and citation

- Randula Abeyweera, Department of Civil Engineering, University of Moratuwa, Sri Lanka
- Loshaka Perera, Department of Finance, Supply Chain and Transportation, North Dakota State University, ND, USA

The tool is released under the [MIT licence](LICENSE). Please cite the paper above and the tool, see [CITATION.cff](CITATION.cff).

Distances from openrouteservice are © openrouteservice.org by HeiGIT, map data © OpenStreetMap contributors, and are shared under the licence CC BY-SA 4.0. Name this source if you publish them.
