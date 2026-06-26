"""
Active Learning Management Command
===================================
Usage:
    python manage.py retrain_from_feedback
    python manage.py retrain_from_feedback --min-corrections 10
    python manage.py retrain_from_feedback --output corrections.csv --dry-run

This command reads user correction feedback from the database and exports
a labeled CSV for retraining.  It does NOT retrain automatically (that
requires the full Jupyter notebook pipeline), but it:

  1. Exports all corrections as a CSV the notebook can merge with spam.csv
  2. Prints a retrain readiness report
  3. Warns when you should retrain

After running this command, open emailclassification.ipynb and run the
'Retrain with Corrections' section which will load the exported CSV.
"""
import csv
import os
from datetime import datetime, timezone

from django.core.management.base import BaseCommand, CommandError
from django.conf import settings

from core.models import ClassificationFeedback, EmailClassification


class Command(BaseCommand):
    help = "Export user corrections for active learning retraining."

    def add_arguments(self, parser):
        parser.add_argument(
            '--min-corrections',
            type=int,
            default=10,
            help='Minimum corrections needed before export is recommended (default: 10)',
        )
        parser.add_argument(
            '--output',
            type=str,
            default=None,
            help='Output CSV file path (default: corrections_YYYYMMDD.csv in project root)',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Print a summary without exporting any file',
        )

    def handle(self, *args, **options):
        min_corrections = options['min_corrections']
        dry_run = options['dry_run']

        # Gather all incorrect predictions that have user feedback
        corrections_qs = ClassificationFeedback.objects.filter(
            is_correct=False
        ).select_related('classification')

        total_feedback = ClassificationFeedback.objects.count()
        total_correct = ClassificationFeedback.objects.filter(is_correct=True).count()
        total_incorrect = corrections_qs.count()

        self.stdout.write(self.style.HTTP_INFO("=" * 55))
        self.stdout.write(self.style.HTTP_INFO("  SPAM CLASSIFIER — ACTIVE LEARNING REPORT"))
        self.stdout.write(self.style.HTTP_INFO("=" * 55))
        self.stdout.write(f"  Total feedback entries    : {total_feedback}")
        self.stdout.write(f"  Correct predictions       : {total_correct}")
        self.stdout.write(
            self.style.WARNING(f"  Incorrect predictions     : {total_incorrect}")
        )

        if total_feedback > 0:
            accuracy = (total_correct / total_feedback) * 100
            self.stdout.write(f"  Estimated field accuracy  : {accuracy:.1f}%")

        self.stdout.write("")

        if total_incorrect < min_corrections:
            self.stdout.write(
                self.style.WARNING(
                    f"  Only {total_incorrect} corrections available. "
                    f"Need at least {min_corrections} to make retraining worthwhile."
                )
            )
            if not dry_run:
                return

        if dry_run:
            self.stdout.write(self.style.SUCCESS("  Dry run: no file written."))
            self._print_sample(corrections_qs)
            return

        # Build correction rows — flip the label
        rows = []
        for fb in corrections_qs:
            clf = fb.classification
            correct_label = 'ham' if clf.classified_as == 'spam' else 'spam'
            rows.append({
                'text': clf.email_text,
                'label': correct_label,
                'original_label': clf.classified_as,
                'confidence': clf.prediction_confidence,
                'feedback_timestamp': fb.feedback_timestamp.isoformat(),
                'comment': fb.user_comment or '',
            })

        output_path = options['output'] or os.path.join(
            settings.BASE_DIR,
            f"corrections_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}.csv"
        )

        with open(output_path, 'w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=rows[0].keys())
            writer.writeheader()
            writer.writerows(rows)

        self.stdout.write(
            self.style.SUCCESS(f"  Exported {len(rows)} corrections to:\n  {output_path}")
        )
        self.stdout.write("")
        self.stdout.write("  NEXT STEPS:")
        self.stdout.write("  1. Open emailclassification.ipynb")
        self.stdout.write("  2. In the 'Load Data' cell, also load the corrections CSV")
        self.stdout.write("  3. Merge corrections with spam.csv (corrections override labels)")
        self.stdout.write("  4. Re-run the full training pipeline")
        self.stdout.write("  5. Save the new best_model_*.pkl to ml_service/models/")
        self.stdout.write("  6. Restart the Django server to load the updated model")

    def _print_sample(self, corrections_qs):
        sample = corrections_qs[:5]
        if sample:
            self.stdout.write("\n  Sample corrections:")
            for fb in sample:
                clf = fb.classification
                correct = 'ham' if clf.classified_as == 'spam' else 'spam'
                snippet = clf.email_text[:60].replace('\n', ' ')
                self.stdout.write(
                    f"  [{clf.classified_as} → {correct}] \"{snippet}...\""
                )
