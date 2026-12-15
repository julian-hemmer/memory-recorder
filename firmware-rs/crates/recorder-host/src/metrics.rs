pub fn snr_db(reference: &[i16], decoded: &[i16]) -> Option<f64> {
    let (signal, noise) = reference.iter().zip(decoded).fold(
        (0.0f64, 0.0f64),
        |(signal, noise), (&expected, &actual)| {
            let expected = f64::from(expected);
            let error = expected - f64::from(actual);
            (signal + expected * expected, noise + error * error)
        },
    );
    if signal == 0.0 {
        return None;
    }
    if noise == 0.0 {
        return Some(f64::INFINITY);
    }
    Some(10.0 * (signal / noise).log10())
}

#[cfg(test)]
mod tests {
    use super::snr_db;

    #[test]
    fn identical_signals_have_infinite_snr() {
        let samples = [100i16, -200, 300];
        assert_eq!(snr_db(&samples, &samples), Some(f64::INFINITY));
    }

    #[test]
    fn silence_has_no_defined_snr() {
        assert_eq!(snr_db(&[0, 0], &[1, 1]), None);
    }

    #[test]
    fn known_ratio() {
        let snr = snr_db(&[1000, 1000], &[900, 1100]).expect("defined");
        assert!((snr - 20.0).abs() < 1e-9);
    }
}
