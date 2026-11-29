"""Local linear Kalman filter; compatible with the existing update API."""
import numpy as np


class KalmanFilter:
    def __init__(self, delta_t=1.0, q_level=0.01, q_trend=0.001, r=10000.0):
        if not np.all(np.isfinite([delta_t, q_level, q_trend, r])) or delta_t <= 0 or min(q_level, q_trend) < 0 or r <= 0:
            raise ValueError('Invalid Kalman parameters')
        self.delta_t = float(delta_t)
        self.F = np.array([[1., delta_t], [0., 1.]])
        self.H = np.array([[1., 0.]])
        self.Q = np.diag([q_level, q_trend])
        self.R = np.array([[r]])
        self.x = np.zeros((2, 1))
        self.P = np.eye(2) * 1000.
        self.initialized = False
        self.innovation = None
        self.innovation_variance = None
        self.gain = None

    def update(self, measurement: float) -> float:
        measurement = float(measurement)
        if not np.isfinite(measurement):
            raise ValueError('Non-finite measurement')
        if not self.initialized:
            self.x[0, 0] = measurement
            self.initialized = True
            return measurement
        xp = self.F @ self.x
        pp = self.F @ self.P @ self.F.T + self.Q
        y = measurement - (self.H @ xp)[0, 0]
        s = (self.H @ pp @ self.H.T + self.R)[0, 0]
        if not np.isfinite(s) or s <= 0:
            raise FloatingPointError('Invalid innovation variance')
        k = pp @ self.H.T / s
        x = xp + k * y
        a = np.eye(2) - k @ self.H
        p = a @ pp @ a.T + k @ self.R @ k.T
        p = (p + p.T) / 2
        if not np.isfinite(x).all() or not np.isfinite(p).all():
            raise FloatingPointError('Non-finite Kalman state')
        if np.linalg.eigvalsh(p)[0] < -1e-10 * max(1., np.linalg.norm(p, 2)):
            raise FloatingPointError('Covariance is not PSD')
        self.x, self.P = x, p
        self.innovation, self.innovation_variance, self.gain = float(y), float(s), k
        return float(x[0, 0])
