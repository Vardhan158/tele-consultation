import React from 'react';
import {
  Pressable,
  ScrollView,
  StatusBar,
  StyleSheet,
  Text,
  useWindowDimensions,
  View,
} from 'react-native';
import type { NativeStackNavigationProp } from '@react-navigation/native-stack';
import {
  SafeAreaView,
  useSafeAreaInsets,
} from 'react-native-safe-area-context';
import {
  ArrowRight,
  CalendarCheck2,
  HeartPulse,
  ShieldCheck,
  Stethoscope,
  Video,
} from 'lucide-react-native';

const FEATURES = [
  {
    title: 'See a specialist',
    description: 'Meet verified clinicians over secure video.',
    Icon: Video,
  },
  {
    title: 'Keep care organized',
    description: 'Find visits, prescriptions and records in one place.',
    Icon: CalendarCheck2,
  },
  {
    title: 'Protect your health data',
    description: 'Access your personal records securely.',
    Icon: ShieldCheck,
  },
];

type Navigation = NativeStackNavigationProp<{ Auth: undefined }>;

const MAX_CONTENT_WIDTH = 500;
const SECTION_SPACING = 24;
const CARD_SPACING = 16;

export default function OnboardingScreen({
  navigation,
}: {
  navigation: Navigation;
}) {
  const { width, fontScale } = useWindowDimensions();
  const { left, right } = useSafeAreaInsets();
  const stackHero =
    Math.min(width - left - right, MAX_CONTENT_WIDTH) < 350 * fontScale;

  return (
    <SafeAreaView style={styles.container}>
      <StatusBar barStyle="dark-content" />
      <ScrollView style={styles.flex} showsVerticalScrollIndicator={false}>
        <View style={styles.contentContainer}>
          <View style={styles.header}>
            <View style={styles.logoIcon}>
              <Stethoscope color="#FFFFFF" size={22} />
            </View>
            <Text style={styles.logoText}>Kaizen Care</Text>
          </View>

          <View style={[styles.heroCard, stackHero && styles.heroCardStacked]}>
            <View style={styles.heroTextContainer}>
              <Text accessibilityRole="header" style={styles.heroTitle}>
                Better care starts here
              </Text>
              <Text style={styles.heroSubtitle}>
                Connect with specialists and manage your care from anywhere.
              </Text>
            </View>

            <View
              accessible={false}
              importantForAccessibility="no-hide-descendants"
              style={styles.heroIllustration}
            >
              <View style={styles.illustrationBgCircle} />
              <View style={styles.illustrationBox}>
                <View style={styles.illustrationInnerBox}>
                  <HeartPulse color="#295255" size={29} strokeWidth={1.7} />
                </View>
                <View style={styles.illustrationLine1} />
                <View style={styles.illustrationLine2} />
              </View>
              <View style={styles.illustrationBadge}>
                <Video color="#295255" size={19} />
              </View>
            </View>
          </View>

          <View>
            <Text accessibilityRole="header" style={styles.sectionTitle}>
              Your care in one place
            </Text>
            <View style={styles.featuresList}>
              {FEATURES.map(({ title, description, Icon }) => (
                <View key={title} style={styles.featureItem}>
                  <View style={styles.featureIconBox}>
                    <Icon color="#295255" size={20} />
                  </View>
                  <View style={styles.flex}>
                    <Text style={styles.featureTitle}>{title}</Text>
                    <Text style={styles.featureDesc}>{description}</Text>
                  </View>
                </View>
              ))}
            </View>
          </View>
        </View>
      </ScrollView>

      <View style={styles.footer}>
        <Pressable
          accessibilityRole="button"
          style={styles.button}
          onPress={() => navigation.replace('Auth')}
        >
          <Text style={styles.buttonText}>Get Started</Text>
          <ArrowRight color="#FFFFFF" size={19} />
        </Pressable>
      </View>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: '#F0F5F7' },
  flex: { flex: 1 },
  contentContainer: {
    width: '100%',
    maxWidth: MAX_CONTENT_WIDTH,
    alignSelf: 'center',
    gap: SECTION_SPACING,
    paddingHorizontal: 20,
    paddingBottom: 20,
    paddingTop: 16,
  },
  header: { flexDirection: 'row', alignItems: 'center' },
  logoIcon: {
    marginRight: 12,
    height: 40,
    width: 40,
    alignItems: 'center',
    justifyContent: 'center',
    borderRadius: 12,
    backgroundColor: '#295255',
  },
  logoText: {
    fontSize: 18,
    fontFamily: 'Poppins-Bold',
    color: '#295255',
    flexShrink: 1,
  },
  heroCard: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
    overflow: 'hidden',
    minHeight: 206,
    borderRadius: 24,
    backgroundColor: '#295255',
    paddingHorizontal: 20,
    paddingVertical: 24,
  },
  heroCardStacked: {
    flexDirection: 'column',
    alignItems: 'stretch',
    gap: CARD_SPACING,
  },
  heroTextContainer: { flexGrow: 1, flexShrink: 1 },
  heroTitle: {
    fontSize: 27,
    lineHeight: 34,
    fontFamily: 'Poppins-Bold',
    color: '#FFFFFF',
  },
  heroSubtitle: {
    marginTop: 8,
    fontSize: 12,
    lineHeight: 20,
    fontFamily: 'Poppins-Regular',
    color: '#DFEEEE',
  },
  heroIllustration: {
    alignSelf: 'center',
    height: 128,
    width: 108,
    alignItems: 'center',
    justifyContent: 'center',
  },
  illustrationBgCircle: {
    position: 'absolute',
    height: 106,
    width: 106,
    borderRadius: 53,
    backgroundColor: '#41696B',
  },
  illustrationBox: {
    width: 76,
    transform: [{ rotate: '-6deg' }],
    borderRadius: 16,
    borderWidth: 2,
    borderColor: '#C2DADB',
    backgroundColor: '#EFF6F5',
    padding: 8,
  },
  illustrationInnerBox: {
    height: 48,
    alignItems: 'center',
    justifyContent: 'center',
    borderRadius: 8,
    backgroundColor: '#D2E5E3',
  },
  illustrationLine1: {
    marginTop: 8,
    height: 4,
    width: 32,
    borderRadius: 2,
    backgroundColor: '#83AAA8',
  },
  illustrationLine2: {
    marginVertical: 4,
    height: 4,
    width: 20,
    borderRadius: 2,
    backgroundColor: '#B0CFCD',
  },
  illustrationBadge: {
    position: 'absolute',
    bottom: 8,
    right: 0,
    height: 36,
    width: 36,
    alignItems: 'center',
    justifyContent: 'center',
    borderRadius: 12,
    backgroundColor: '#FFFFFF',
  },
  sectionTitle: {
    marginBottom: CARD_SPACING,
    fontSize: 16,
    fontFamily: 'Poppins-SemiBold',
    color: '#162623',
  },
  featuresList: { gap: CARD_SPACING },
  featureItem: {
    flexDirection: 'row',
    alignItems: 'center',
    borderRadius: 16,
    borderWidth: 1,
    borderColor: '#DCE7E9',
    backgroundColor: '#FFFFFF',
    paddingHorizontal: 16,
    paddingVertical: 16,
  },
  featureIconBox: {
    marginRight: 12,
    height: 40,
    width: 40,
    alignItems: 'center',
    justifyContent: 'center',
    borderRadius: 12,
    backgroundColor: '#F0F5F7',
  },
  featureTitle: {
    fontSize: 13,
    lineHeight: 20,
    fontFamily: 'Poppins-SemiBold',
    color: '#162623',
  },
  featureDesc: {
    fontSize: 12,
    lineHeight: 18,
    fontFamily: 'Poppins-Regular',
    color: '#577877',
  },
  footer: {
    width: '100%',
    maxWidth: MAX_CONTENT_WIDTH,
    alignSelf: 'center',
    paddingHorizontal: 20,
    paddingBottom: 12,
    paddingTop: 8,
  },
  button: {
    minHeight: 54,
    width: '100%',
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    borderRadius: 16,
    backgroundColor: '#295255',
    paddingHorizontal: 16,
    paddingVertical: 12,
  },
  buttonText: {
    marginRight: 8,
    fontSize: 16,
    fontFamily: 'Poppins-SemiBold',
    color: '#FFFFFF',
    flexShrink: 1,
  },
});
