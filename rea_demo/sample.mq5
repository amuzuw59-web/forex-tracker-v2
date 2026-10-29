input int EmaPeriod = 20;
input double RiskPercent = 0.5;

void OnTick()
{
    double rsiValue = 55;
    double closePrice = 1.12;
    double emaValue = 1.11;

    if ((rsiValue > 50) && (closePrice > emaValue))
    {
        // Example condition only; no order is placed.
        Print("Possible BUY signal");
    }

    if ((rsiValue < 30) && (closePrice < emaValue))
    {
        // Example condition only; no order is placed.
        Print("Possible SELL signal");
    }
}
