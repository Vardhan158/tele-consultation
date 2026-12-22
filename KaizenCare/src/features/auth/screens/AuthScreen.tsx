import React, { useState } from 'react';
import {
  ActivityIndicator,
  Keyboard,
  KeyboardAvoidingView,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Switch,
  Text,
  TextInput,
  View,
} from 'react-native';
import type { TextInputProps } from 'react-native';
import { Eye, EyeOff, Stethoscope } from 'lucide-react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { apiClient } from '../../../api/client';
import { useAuthStore } from '../../../store/authStore';

type Mode = 'login' | 'register' | 'verify' | 'recovery' | 'reset';

const TITLES: Record<Mode, string> = {
  login: 'Welcome Back',
  register: 'Create Account',
  verify: 'Verify Your Email',
  recovery: 'Forgot Password',
  reset: 'Reset Password',
};

const ACTIONS: Record<Mode, string> = {
  ...TITLES,
  login: 'Sign In',
  verify: 'Verify Email',
  recovery: 'Send Reset Email',
};

const EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

function Field({
  label,
  password,
  ...props
}: TextInputProps & { label: string; password?: boolean }) {
  const [visible, setVisible] = useState(false);
  const VisibilityIcon = visible ? EyeOff : Eye;

  return (
    <View style={styles.field}>
      <Text style={styles.label}>{label}</Text>
      <View style={styles.inputFrame}>
        <TextInput
          placeholderTextColor="#577877"
          {...props}
          accessibilityLabel={label}
          secureTextEntry={password && !visible}
          style={styles.input}
        />
        {password && (
          <Pressable
            accessibilityRole="button"
            accessibilityLabel={
              (visible ? 'Hide ' : 'Show ') + label.toLowerCase()
            }
            disabled={props.editable === false}
            onPress={() => setVisible(current => !current)}
            style={styles.visibility}
          >
            <VisibilityIcon color="#295255" size={20} />
          </Pressable>
        )}
      </View>
    </View>
  );
}

function FormLink({
  label,
  disabled,
  onPress,
}: {
  label: string;
  disabled: boolean;
  onPress: () => void;
}) {
  return (
    <Pressable
      accessibilityRole="link"
      disabled={disabled}
      onPress={onPress}
      style={styles.link}
    >
      <Text style={styles.linkText}>{label}</Text>
    </Pressable>
  );
}

export default function AuthScreen() {
  const [mode, setMode] = useState<Mode>('login');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [fullName, setFullName] = useState('');
  const [phone, setPhone] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [termsAccepted, setTermsAccepted] = useState(false);
  const [code, setCode] = useState('');
  const [resetToken, setResetToken] = useState('');
  const [verificationBack, setVerificationBack] = useState<
    'login' | 'register'
  >('register');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [success, setSuccess] = useState('');
  const setAuth = useAuthStore(state => state.setAuth);

  const isCredentials = mode === 'login' || mode === 'register';
  const needsPassword = isCredentials || mode === 'reset';
  const needsConfirmation = mode === 'register' || mode === 'reset';

  function changeMode(nextMode: Mode) {
    Keyboard.dismiss();
    setError('');
    setNotice('');
    setSuccess('');
    setMode(nextMode);
  }

  function openVerification(back: 'login' | 'register') {
    setVerificationBack(back);
    setCode('');
    changeMode('verify');
  }

  function openRecovery() {
    setPassword('');
    setConfirmPassword('');
    setResetToken('');
    changeMode('recovery');
  }

  function validate(address: string): string {
    if (
      mode !== 'reset' &&
      (address.length > 320 || !EMAIL_PATTERN.test(address))
    ) {
      return 'Enter a valid email address.';
    }
    if (needsPassword && !password) {
      return 'Enter your password.';
    }
    if (needsConfirmation && (password.length < 8 || password.length > 128)) {
      return 'Use 8 to 128 characters for your password.';
    }
    if (needsConfirmation && password !== confirmPassword) {
      return 'The passwords do not match.';
    }
    if (mode === 'register') {
      const nameLength = fullName.trim().length;
      const mobile = phone.trim().replace(/[\s()-]/g, '');
      if (nameLength < 2 || nameLength > 100) {
        return 'Enter a full name of 2 to 100 characters.';
      }
      if (phone.trim().length > 32 || !/^(?:\+91|0|\+)?\d{10}$/.test(mobile)) {
        return 'Enter a valid 10-digit mobile number.';
      }
      if (!termsAccepted) {
        return 'Accept the Terms of Service and Privacy Policy to register.';
      }
    }
    if (mode === 'verify' && !/^\d{6}$/.test(code)) {
      return 'Enter the six-digit verification code.';
    }
    if (mode === 'reset' && !resetToken.trim()) {
      return 'Enter the password reset token from your email.';
    }
    return '';
  }

  async function submit() {
    if (loading) {
      return;
    }
    const address = email.trim().toLowerCase();
    const validationError = validate(address);
    setError(validationError);
    setNotice('');
    setSuccess('');
    if (validationError) {
      return;
    }

    Keyboard.dismiss();
    setLoading(true);
    try {
      switch (mode) {
        case 'login': {
          const response = await apiClient.post('/api/v1/auth/login', {
            email: address,
            password,
          });
          const token = response.data.token || response.data.access_token;
          const profile = await apiClient.get('/patient/profile', {
            headers: token ? { Authorization: 'Bearer ' + token } : undefined,
          });
          await setAuth(token, profile.data);
          break;
        }
        case 'register':
          await apiClient.post('/api/v1/auth/register', {
            email: address,
            password,
            full_name: fullName.trim(),
            mobile_number: phone.trim(),
            confirm_password: confirmPassword,
            terms_version: 'v1.0',
            terms_accepted: termsAccepted,
          });
          setEmail(address);
          openVerification('register');
          break;
        case 'verify':
          await apiClient.post('/api/v1/auth/verify-email', {
            email: address,
            code,
          });
          setEmail(address);
          setPassword('');
          setConfirmPassword('');
          setTermsAccepted(false);
          setCode('');
          changeMode('login');
          setSuccess('Email verified successfully. You can now sign in.');
          break;
        case 'recovery':
          await apiClient.post('/auth/recovery', { email: address });
          changeMode('reset');
          setNotice(
            'If an account exists, a password reset token has been sent.',
          );
          break;
        case 'reset':
          await apiClient.post('/auth/recovery/reset', {
            token: resetToken.trim(),
            password,
          });
          setPassword('');
          setConfirmPassword('');
          setResetToken('');
          changeMode('login');
          setSuccess('Password reset successfully. You can now sign in.');
          break;
      }
    } catch (cause) {
      setError(
        cause instanceof Error
          ? cause.message
          : 'Something went wrong. Please try again.',
      );
    } finally {
      setLoading(false);
    }
  }

  return (
    <SafeAreaView style={styles.screen}>
      <KeyboardAvoidingView
        style={styles.screen}
        behavior={Platform.OS === 'ios' ? 'padding' : undefined}
      >
        <ScrollView
          keyboardShouldPersistTaps="handled"
          keyboardDismissMode="on-drag"
        >
          <View style={styles.content}>
            <View style={styles.brand}>
              <View style={styles.logoIcon}>
                <Stethoscope color="#FFFFFF" size={22} />
              </View>
              <View style={styles.brandText}>
                <Text style={styles.logoText}>Kaizen Care</Text>
                <Text style={styles.description}>Patient Mobile Portal</Text>
              </View>
            </View>

            <View style={styles.card}>
              <Text accessibilityRole="header" style={styles.heading}>
                {TITLES[mode]}
              </Text>

              {mode === 'verify' && (
                <Text style={styles.description}>
                  Enter the six-digit code sent to your registration email.
                </Text>
              )}
              {mode === 'recovery' && (
                <Text style={styles.description}>
                  Enter your email address to request a password reset token.
                </Text>
              )}

              {mode === 'register' && (
                <>
                  <Field
                    label="Full Name"
                    value={fullName}
                    onChangeText={setFullName}
                    autoComplete="name"
                    editable={!loading}
                  />
                  <Field
                    label="Phone Number"
                    value={phone}
                    onChangeText={setPhone}
                    placeholder="+91 98765 43210"
                    keyboardType="phone-pad"
                    autoComplete="tel"
                    editable={!loading}
                  />
                </>
              )}
              {mode !== 'reset' && (
                <Field
                  label="Email Address"
                  value={email}
                  onChangeText={setEmail}
                  autoCapitalize="none"
                  autoCorrect={false}
                  keyboardType="email-address"
                  autoComplete="email"
                  editable={!loading}
                />
              )}
              {mode === 'verify' && (
                <Field
                  label="Verification Code"
                  value={code}
                  onChangeText={setCode}
                  keyboardType="number-pad"
                  autoComplete="one-time-code"
                  maxLength={6}
                  editable={!loading}
                />
              )}
              {mode === 'reset' && (
                <Field
                  label="Reset Token"
                  value={resetToken}
                  onChangeText={setResetToken}
                  autoCapitalize="none"
                  autoCorrect={false}
                  editable={!loading}
                />
              )}
              {needsPassword && (
                <Field
                  key={mode}
                  label={mode === 'reset' ? 'New Password' : 'Password'}
                  value={password}
                  onChangeText={setPassword}
                  password
                  autoCapitalize="none"
                  autoCorrect={false}
                  autoComplete={
                    mode === 'login' ? 'current-password' : 'new-password'
                  }
                  editable={!loading}
                />
              )}
              {needsConfirmation && (
                <Field
                  key={mode + '-confirm'}
                  label="Confirm Password"
                  value={confirmPassword}
                  onChangeText={setConfirmPassword}
                  password
                  autoCapitalize="none"
                  autoCorrect={false}
                  autoComplete="new-password"
                  editable={!loading}
                />
              )}
              {mode === 'register' && (
                <View style={styles.terms}>
                  <Switch
                    accessibilityLabel="Accept the Terms of Service and Privacy Policy"
                    value={termsAccepted}
                    onValueChange={setTermsAccepted}
                    disabled={loading}
                    trackColor={{ false: '#DCE7E9', true: '#83AAA8' }}
                    thumbColor={termsAccepted ? '#295255' : '#FFFFFF'}
                  />
                  <Text style={[styles.label, styles.termsText]}>
                    I accept the Terms of Service and Privacy Policy.
                  </Text>
                </View>
              )}
              {mode === 'login' && (
                <View style={styles.forgot}>
                  <FormLink
                    label="Forgot Password?"
                    disabled={loading}
                    onPress={openRecovery}
                  />
                </View>
              )}

              {notice ? (
                <Text
                  accessibilityLiveRegion="polite"
                  style={styles.description}
                >
                  {notice}
                </Text>
              ) : null}
              {success ? (
                <Text accessibilityLiveRegion="polite" style={styles.success}>
                  {success}
                </Text>
              ) : null}
              {error ? (
                <Text
                  accessibilityRole="alert"
                  accessibilityLiveRegion="assertive"
                  style={styles.error}
                >
                  {error}
                </Text>
              ) : null}

              <Pressable
                accessibilityRole="button"
                accessibilityLabel={ACTIONS[mode]}
                accessibilityState={{ busy: loading, disabled: loading }}
                disabled={loading}
                onPress={submit}
                style={[styles.primary, loading && styles.loading]}
              >
                {loading ? (
                  <ActivityIndicator color="#FFFFFF" />
                ) : (
                  <Text style={styles.primaryText}>{ACTIONS[mode]}</Text>
                )}
              </Pressable>
              {isCredentials && (
                <View style={styles.accountPrompt}>
                  <Text style={styles.description}>
                    {mode === 'login'
                      ? "Don't have an account?"
                      : 'Already have an account?'}
                  </Text>
                  <FormLink
                    label={mode === 'login' ? 'Register Now' : 'Sign In'}
                    disabled={loading}
                    onPress={() => {
                      setPassword('');
                      setConfirmPassword('');
                      changeMode(mode === 'login' ? 'register' : 'login');
                    }}
                  />
                </View>
              )}
              {(mode === 'register' ||
                (mode === 'login' &&
                  /verification is required/i.test(error))) && (
                <FormLink
                  label="Already have a verification code?"
                  disabled={loading}
                  onPress={() => openVerification(mode)}
                />
              )}
              {!isCredentials && (
                <FormLink
                  label={
                    mode === 'verify' && verificationBack === 'register'
                      ? 'Back to Register'
                      : 'Back to Login'
                  }
                  disabled={loading}
                  onPress={() => {
                    if (mode === 'reset') {
                      setResetToken('');
                      setPassword('');
                      setConfirmPassword('');
                    }
                    changeMode(mode === 'verify' ? verificationBack : 'login');
                  }}
                />
              )}
            </View>
          </View>
        </ScrollView>
      </KeyboardAvoidingView>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: '#F0F5F7' },
  content: {
    width: '100%',
    maxWidth: 500,
    alignSelf: 'center',
    paddingHorizontal: 20,
    paddingTop: 16,
    paddingBottom: 24,
    gap: 24,
  },
  brand: { flexDirection: 'row', alignItems: 'center', gap: 12 },
  logoIcon: {
    height: 40,
    width: 40,
    alignItems: 'center',
    justifyContent: 'center',
    borderRadius: 12,
    backgroundColor: '#295255',
  },
  brandText: { flexShrink: 1 },
  logoText: { fontFamily: 'Poppins-Bold', fontSize: 18, color: '#295255' },
  description: {
    fontFamily: 'Poppins-Regular',
    fontSize: 13,
    color: '#577877',
  },
  card: {
    borderWidth: 1,
    borderColor: '#DCE7E9',
    borderRadius: 24,
    padding: 16,
    gap: 16,
    backgroundColor: '#FFFFFF',
  },
  heading: { fontFamily: 'Poppins-Bold', fontSize: 20, color: '#295255' },
  accountPrompt: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    justifyContent: 'center',
    alignItems: 'center',
    columnGap: 6,
  },
  field: { gap: 6 },
  label: { fontFamily: 'Poppins-SemiBold', color: '#162623', fontSize: 13 },
  inputFrame: {
    flexDirection: 'row',
    alignItems: 'center',
    minHeight: 48,
    backgroundColor: '#F0F5F7',
    borderColor: '#DCE7E9',
    borderWidth: 1,
    borderRadius: 12,
  },
  input: {
    flex: 1,
    color: '#162623',
    fontFamily: 'Poppins-Regular',
    fontSize: 15,
    paddingHorizontal: 12,
    paddingVertical: 12,
  },
  visibility: {
    minWidth: 44,
    minHeight: 44,
    justifyContent: 'center',
    alignItems: 'center',
  },
  terms: { flexDirection: 'row', alignItems: 'center', gap: 8 },
  termsText: { flex: 1, fontFamily: 'Poppins-Regular' },
  forgot: { alignItems: 'flex-end' },
  link: { minHeight: 44, justifyContent: 'center', alignItems: 'center' },
  linkText: {
    fontFamily: 'Poppins-SemiBold',
    fontSize: 13,
    color: '#295255',
    textAlign: 'center',
  },
  primary: {
    minHeight: 54,
    paddingVertical: 12,
    paddingHorizontal: 16,
    borderRadius: 16,
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: '#295255',
  },
  loading: { opacity: 0.75 },
  primaryText: {
    fontFamily: 'Poppins-SemiBold',
    fontSize: 16,
    color: '#FFFFFF',
    textAlign: 'center',
  },
  success: { fontFamily: 'Poppins-Regular', fontSize: 13, color: '#027A48' },
  error: { fontFamily: 'Poppins-Regular', fontSize: 13, color: '#B42318' },
});
