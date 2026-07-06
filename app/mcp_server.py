from mcp.server.fastmcp import FastMCP
import numpy as np

# Initialize FastMCP Server
mcp = FastMCP("bi_copilot_server")

@mcp.tool()
def calculate_growth_rate(previous: float, current: float) -> str:
    """Calculates the percentage growth rate between two periods.

    Args:
        previous: The value from the previous period (e.g. last month's sales).
        current: The value from the current period (e.g. this month's sales).

    Returns:
        A string summarizing the growth percentage or 'N/A' if previous is zero.
    """
    if previous == 0:
        return "N/A (Previous period is 0)"
    growth = ((current - previous) / previous) * 100
    sign = "+" if growth >= 0 else ""
    return f"{sign}{growth:.2f}%"

@mcp.tool()
def detect_anomalies(data: list[float], threshold: float = 1.5) -> list[dict]:
    """Analyzes a list of numbers to detect statistical outliers/anomalies using standard deviations.

    Args:
        data: A list of floats representing business metrics over time (e.g. daily sales).
        threshold: The number of standard deviations from the mean to qualify as an anomaly.

    Returns:
        A list of dictionaries detailing the index, value, and deviation score for each anomaly.
    """
    if len(data) < 3:
        return []  # Not enough data points to compute deviation reliably

    mean = float(np.mean(data))
    std = float(np.std(data))
    if std == 0:
        return []

    anomalies = []
    for idx, val in enumerate(data):
        z_score = (val - mean) / std
        if abs(z_score) > threshold:
            anomalies.append({
                "index": idx,
                "value": val,
                "z_score": round(z_score, 2),
                "severity": "CRITICAL" if abs(z_score) > 2.0 else "WARNING"
            })
    return anomalies

@mcp.tool()
def forecast_next_periods(historical_data: list[float], periods: int = 3) -> list[float]:
    """Generates simple linear trend forecasting for future periods based on historical values.

    Args:
        historical_data: List of floats representing consecutive historical data points.
        periods: Number of future periods to forecast.

    Returns:
        A list of forecasted floats for the next periods.
    """
    if len(historical_data) < 2:
        return historical_data  # Cannot calculate slope with less than 2 points

    x = np.arange(len(historical_data))
    y = np.array(historical_data)
    
    # Simple linear regression (y = mx + c)
    slope, intercept = np.polyfit(x, y, 1)
    
    forecasted = []
    for i in range(periods):
        next_x = len(historical_data) + i
        next_val = float(slope * next_x + intercept)
        forecasted.append(round(max(0.0, next_val), 2)) # Prevent negative forecasting values
        
    return forecasted

if __name__ == "__main__":
    mcp.run()
